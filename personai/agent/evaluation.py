"""Durable, independent acceptance records for Harness runs.

Execution status belongs to the provider/runtime. Acceptance status belongs to a
separate record so a completed model run can still be rejected or blocked
without rewriting its execution history.

Every record is bound to the exact output it judged: the message version and
completion time the session had when acceptance began. A follow-up turn, an
appended instruction or a reconverge moves those values, so the old verdict is
reported as ``stale`` and a fresh record has to be opened for the new output.
Older records stay in the table as history; nothing is overwritten.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from personai.agent import sessions as agent_sessions
from personai.common import event_bus
from personai.config import get_personai_dir

_write_lock = threading.Lock()

_TABLE = "agent_session_evaluations"
_TERMINAL_EXECUTION = {"completed", "failed", "cancelled", "interrupted"}
_ACCEPTANCE_STATUSES = {"evaluating", "accepted", "rejected", "blocked"}
_FINAL_ACCEPTANCE = {"accepted", "rejected", "blocked"}

_CREATE_TABLE = f"""
CREATE TABLE IF NOT EXISTS {_TABLE} (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL,
    criteria_json TEXT NOT NULL DEFAULT '[]',
    results_json TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT '',
    evaluator_id TEXT NOT NULL DEFAULT '',
    execution_version INTEGER NOT NULL DEFAULT 0,
    execution_completed_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY (session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE
)
"""


class _ClosingConnection(sqlite3.Connection):
    """Commit/rollback and close each short-lived evaluation connection."""

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _db_path() -> Path:
    return get_personai_dir() / "agent-sessions.db"


def _connect(*, read_only: bool = False) -> sqlite3.Connection:
    """Open a short-lived connection without touching the schema.

    A reader must never issue DDL: while a read scope holds a shared lock on
    this same database, a second connection asking for a write lock would wait
    on a lock its own thread owns, then fail with "database is locked".
    """
    if read_only:
        shared = agent_sessions.snapshot_connection()
        if shared is not None:
            # A second reader blocks behind a writer waiting for the outer
            # snapshot to release its read lock. Borrow the same transaction.
            # Its context manager leaves ownership with read_snapshot().
            return shared
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0, factory=_ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Create or upgrade the acceptance table; called on write paths only."""
    conn.execute(_CREATE_TABLE)
    columns = {
        str(row["name"])
        for row in conn.execute(f"PRAGMA table_info({_TABLE})").fetchall()
    }
    if "execution_version" not in columns:
        _migrate_single_record_schema(conn)
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_session_evaluations_status "
        f"ON {_TABLE}(status, updated_at)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_session_evaluations_session "
        f"ON {_TABLE}(session_id, created_at)"
    )


def _migrate_single_record_schema(conn: sqlite3.Connection) -> None:
    """Upgrade the first schema (one UNIQUE row per session, no version link).

    Legacy verdicts are kept but carry execution_version -1, which never
    matches a real message version, so they always read as stale.
    """
    legacy = f"{_TABLE}_legacy"
    conn.execute("DROP INDEX IF EXISTS idx_session_evaluations_status")
    conn.execute(f"ALTER TABLE {_TABLE} RENAME TO {legacy}")
    conn.execute(_CREATE_TABLE)
    conn.execute(
        f"""
        INSERT INTO {_TABLE}
            (id, session_id, status, criteria_json, results_json, summary,
             evaluator_id, execution_version, execution_completed_at,
             created_at, updated_at, completed_at)
        SELECT id, session_id, status, criteria_json, results_json, summary,
               evaluator_id, -1, '', created_at, updated_at, completed_at
        FROM {legacy}
        """
    )
    conn.execute(f"DROP TABLE {legacy}")


def _decode_list(raw: Any) -> list:
    try:
        value = json.loads(str(raw or ""))
    except (TypeError, json.JSONDecodeError):
        return []
    return value if isinstance(value, list) else []


def _item(row: Optional[sqlite3.Row | dict]) -> Optional[dict]:
    if row is None:
        return None
    value = dict(row)
    value["criteria"] = _decode_list(value.pop("criteria_json", "[]"))
    value["results"] = _decode_list(value.pop("results_json", "[]"))
    # Rows written by the first schema have no version link: -1 never matches
    # a real message version, so such a verdict is always reported stale.
    raw_version = value.get("execution_version")
    value["execution_version"] = int(raw_version) if raw_version is not None else -1
    value["execution_completed_at"] = str(value.get("execution_completed_at") or "")
    return value


def _table_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (_TABLE,),
    ).fetchone()
    return row is not None


def _latest_row(conn: sqlite3.Connection, session_id: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        f"SELECT * FROM {_TABLE} WHERE session_id = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (session_id,),
    ).fetchone()


def _read(session_id: str) -> Optional[dict]:
    """Pure read used by snapshots and details during a live read scope."""
    normalized = str(session_id or "").strip()
    if not normalized:
        return None
    with _connect(read_only=True) as conn:
        if not _table_exists(conn):
            return None
        row = _latest_row(conn, normalized)
    return _item(row)


def _read_back(session_id: str) -> Optional[dict]:
    """Read the record this call just wrote, leaving the schema in place."""
    normalized = str(session_id or "").strip()
    if not normalized:
        return None
    with _connect() as conn:
        _ensure_schema(conn)
        row = _latest_row(conn, normalized)
    return _item(row)


def get(session_id: str) -> Optional[dict]:
    """Return the newest record without creating the table."""
    return _read(session_id)


def list_history(session_id: str, *, limit: int = 50) -> list[dict]:
    """Return every record for a session, newest first, without DDL."""
    normalized = str(session_id or "").strip()
    if not normalized:
        return []
    with _connect(read_only=True) as conn:
        if not _table_exists(conn):
            return []
        rows = conn.execute(
            f"SELECT * FROM {_TABLE} WHERE session_id = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (normalized, max(1, min(int(limit), 500))),
        ).fetchall()
    return [item for item in (_item(row) for row in rows) if item is not None]


def is_stale(
    evaluation: Optional[Mapping[str, Any]],
    *,
    session: Mapping[str, Any],
    latest_version: int,
) -> bool:
    """True when the record no longer describes the session's current output."""
    if not evaluation:
        return False
    return (
        str(session.get("status") or "") != "completed"
        or int(evaluation.get("execution_version") or 0) != int(latest_version or 0)
        or str(evaluation.get("execution_completed_at") or "")
        != str(session.get("completed_at") or "")
    )


def project(
    evaluation: Optional[Mapping[str, Any]],
    *,
    session: Mapping[str, Any],
    latest_version: int,
) -> Optional[dict]:
    """Attach the freshness verdict callers need; pure, no database access."""
    if evaluation is None:
        return None
    view = dict(evaluation)
    view["currentVersion"] = int(latest_version or 0)
    view["stale"] = is_stale(evaluation, session=session, latest_version=latest_version)
    return view


def resolve(session_id: str) -> Optional[dict]:
    """Return the newest record projected against the live session state."""
    normalized = str(session_id or "").strip()
    session = agent_sessions.get_session(normalized)
    if session is None:
        return None
    evaluation = get(normalized)
    if evaluation is None:
        return None
    stats = agent_sessions.message_stats(normalized)
    return project(evaluation, session=session, latest_version=stats["latestVersion"])


def resolve_history(session_id: str) -> list[dict]:
    normalized = str(session_id or "").strip()
    session = agent_sessions.get_session(normalized)
    if session is None:
        return []
    stats = agent_sessions.message_stats(normalized)
    return [
        project(item, session=session, latest_version=stats["latestVersion"])
        for item in list_history(normalized)
    ]


def _normalize_criteria(criteria: Optional[Iterable[Any]]) -> list[dict]:
    output: list[dict] = []
    for index, raw in enumerate(criteria or ()):
        if isinstance(raw, str):
            label = raw.strip()
            criterion_id = f"criterion-{index + 1}"
            required = True
        elif isinstance(raw, dict):
            label = str(raw.get("label") or raw.get("name") or "").strip()
            criterion_id = str(raw.get("id") or f"criterion-{index + 1}").strip()
            required = bool(raw.get("required", True))
        else:
            continue
        if not label:
            continue
        output.append({"id": criterion_id, "label": label, "required": required})
    return output


def _normalize_results(results: Optional[Iterable[Any]]) -> list[dict]:
    return [
        dict(item) if isinstance(item, dict) else {"value": item}
        for item in (results or ())
    ]


def begin(
    session_id: str,
    *,
    criteria: Optional[Iterable[Any]] = None,
    evaluator_id: str = "",
) -> dict:
    """Open acceptance for the session's current completed output.

    A record that still matches the current output is returned as
    ``already_started``. A stale one (the session ran again since) is left in
    history and a new record bound to the new output is created.
    """
    normalized = str(session_id or "").strip()
    session = agent_sessions.get_session(normalized)
    if session is None:
        return {"ok": False, "reason": "session_not_found", "sessionId": normalized}
    stats = agent_sessions.message_stats(normalized)
    latest_version = int(stats["latestVersion"])
    execution_status = str(session.get("status") or "")
    normalized_criteria = _normalize_criteria(criteria)
    from personai.agent.contract import merge_acceptance_criteria
    spec = agent_sessions.get_harness_spec(normalized) or {}
    normalized_criteria = merge_acceptance_criteria(spec.get("taskContract"), normalized_criteria)
    evaluation_id = f"agent-evaluation-{uuid.uuid4().hex[:16]}"
    now = _now_iso()
    with _write_lock, _connect() as conn:
        _ensure_schema(conn)
        existing = _item(_latest_row(conn, normalized))
        if existing is not None and not is_stale(
            existing, session=session, latest_version=latest_version,
        ):
            return {
                "ok": True,
                "reason": "already_started",
                "sessionId": normalized,
                "evaluation": project(
                    existing, session=session, latest_version=latest_version,
                ),
            }
        if execution_status != "completed":
            return {
                "ok": False,
                "reason": "execution_not_completed",
                "sessionId": normalized,
                "executionStatus": execution_status,
            }
        conn.execute(
            f"""
            INSERT INTO {_TABLE}
                (id, session_id, status, criteria_json, results_json,
                 summary, evaluator_id, execution_version,
                 execution_completed_at, created_at, updated_at)
            VALUES (?, ?, 'evaluating', ?, '[]', '', ?, ?, ?, ?, ?)
            """,
            (
                evaluation_id,
                normalized,
                json.dumps(normalized_criteria, ensure_ascii=False, separators=(",", ":")),
                str(evaluator_id or "").strip(),
                latest_version,
                str(session.get("completed_at") or ""),
                now,
                now,
            ),
        )
    evaluation = project(
        _read_back(normalized), session=session, latest_version=latest_version,
    )
    event_bus.publish(
        "agent.evaluation.started",
        {"sessionId": normalized, "evaluation": evaluation},
        source="agent_evaluation",
    )
    return {
        "ok": True,
        "reason": "evaluation_started",
        "sessionId": normalized,
        "evaluation": evaluation,
    }


def update(
    session_id: str,
    *,
    status: str,
    results: Optional[Iterable[Any]] = None,
    summary: str = "",
    evaluator_id: Optional[str] = None,
) -> dict:
    """Record a verdict on the newest record, refusing to judge outdated output."""
    normalized = str(session_id or "").strip()
    normalized_status = str(status or "").strip().lower()
    if normalized_status not in _ACCEPTANCE_STATUSES:
        return {"ok": False, "reason": "invalid_evaluation_status", "sessionId": normalized}
    session = agent_sessions.get_session(normalized)
    if session is None:
        return {"ok": False, "reason": "session_not_found", "sessionId": normalized}
    stats = agent_sessions.message_stats(normalized)
    latest_version = int(stats["latestVersion"])
    current = get(normalized)
    if current is None:
        return {"ok": False, "reason": "evaluation_not_started", "sessionId": normalized}
    if is_stale(current, session=session, latest_version=latest_version):
        return {
            "ok": False,
            "reason": "evaluation_stale",
            "sessionId": normalized,
            "evaluation": project(current, session=session, latest_version=latest_version),
        }
    from personai.agent.artifacts import link_results
    try:
        normalized_results = link_results(normalized, _normalize_results(results), current['criteria'])
    except ValueError as exc:
        return {'ok': False, 'reason': str(exc), 'sessionId': normalized}
    now = _now_iso()
    completed_at = now if normalized_status in _FINAL_ACCEPTANCE else None
    fields = ["status = ?", "results_json = ?", "summary = ?", "updated_at = ?", "completed_at = ?"]
    values: list[Any] = [
        normalized_status,
        json.dumps(normalized_results, ensure_ascii=False, separators=(",", ":")),
        str(summary or "").strip(),
        now,
        completed_at,
    ]
    if evaluator_id is not None:
        fields.append("evaluator_id = ?")
        values.append(str(evaluator_id or "").strip())
    values.append(str(current["id"]))
    with _write_lock, _connect() as conn:
        cursor = conn.execute(
            f"UPDATE {_TABLE} SET " + ", ".join(fields) + " WHERE id = ?",
            values,
        )
        if cursor.rowcount <= 0:
            return {"ok": False, "reason": "evaluation_not_started", "sessionId": normalized}
    evaluation = project(
        _read_back(normalized), session=session, latest_version=latest_version,
    )
    event_bus.publish(
        "agent.evaluation.updated",
        {"sessionId": normalized, "evaluation": evaluation},
        source="agent_evaluation",
    )
    return {
        "ok": True,
        "reason": "evaluation_updated",
        "sessionId": normalized,
        "evaluation": evaluation,
    }


def delete(session_id: str) -> bool:
    """Remove every acceptance record of a session (history included)."""
    normalized = str(session_id or "").strip()
    if not normalized:
        return False
    with _write_lock, _connect() as conn:
        _ensure_schema(conn)
        cursor = conn.execute(
            f"DELETE FROM {_TABLE} WHERE session_id = ?",
            (normalized,),
        )
    return cursor.rowcount > 0


def is_terminal_status(status: str) -> bool:
    return str(status or "").strip() in _TERMINAL_EXECUTION

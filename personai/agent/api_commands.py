"""Durable HTTP command idempotency receipts.

Only command identity and response data are stored. Authentication tokens,
Authorization headers, and raw request bodies do not belong in this database.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from personai.config import get_personai_dir

_schema_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _db_path() -> Path:
    return get_personai_dir() / "agent-api.db"


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0, factory=_ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    with _schema_lock:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS agent_api_commands (
                device_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                operation TEXT NOT NULL,
                request_hash TEXT NOT NULL,
                state TEXT NOT NULL
                    CHECK (state IN ('in_progress', 'completed')),
                status_code INTEGER,
                data_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                PRIMARY KEY (device_id, idempotency_key)
            );
            CREATE INDEX IF NOT EXISTS idx_agent_api_commands_state
                ON agent_api_commands(state, updated_at);
            """
        )
        conn.commit()
    return conn


def _required(value: str, name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{name} must not be empty")
    if len(normalized) > 512:
        raise ValueError(f"{name} must not exceed 512 characters")
    return normalized


def _identity(
    device_id: str,
    key: str,
    operation: str,
    request_hash: str,
) -> tuple[str, str, str, str]:
    return (
        _required(device_id, "device_id"),
        _required(key, "key"),
        _required(operation, "operation"),
        _required(request_hash, "request_hash"),
    )


def _result(result: str, device_id: str, key: str, operation: str) -> dict:
    return {
        "result": result,
        "device_id": device_id,
        "key": key,
        "operation": operation,
    }


def _replay(row: sqlite3.Row) -> dict:
    try:
        data = json.loads(str(row["data_json"] or "null"))
    except (TypeError, json.JSONDecodeError):
        data = None
    return {
        **_result(
            "replay",
            str(row["device_id"]),
            str(row["idempotency_key"]),
            str(row["operation"]),
        ),
        "status_code": int(row["status_code"]),
        "data": data,
    }


def _claim(
    db_path: Path | None,
    device_id: str,
    key: str,
    operation: str,
    request_hash: str,
) -> dict:
    """Claim a key atomically or report replay, in-progress, or conflict."""
    identity = _identity(device_id, key, operation, request_hash)
    device, idem_key, op, body_hash = identity
    now = _now_iso()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT * FROM agent_api_commands
            WHERE device_id = ? AND idempotency_key = ?
            """,
            (device, idem_key),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO agent_api_commands
                    (device_id, idempotency_key, operation, request_hash,
                     state, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'in_progress', ?, ?)
                """,
                (device, idem_key, op, body_hash, now, now),
            )
            return _result("acquired", device, idem_key, op)
        if row["operation"] != op or row["request_hash"] != body_hash:
            return _result("conflict", device, idem_key, op)
        if row["state"] == "completed":
            return _replay(row)
        return _result("in_progress", device, idem_key, op)


def _complete(
    db_path: Path | None,
    device_id: str,
    key: str,
    operation: str,
    request_hash: str,
    status_code: int,
    data: Any,
) -> dict:
    """Complete a matching claim; repeated completion returns its replay."""
    identity = _identity(device_id, key, operation, request_hash)
    device, idem_key, op, body_hash = identity
    http_status = int(status_code)
    if http_status < 100 or http_status > 599:
        raise ValueError("status_code must be between 100 and 599")
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    now = _now_iso()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT * FROM agent_api_commands
            WHERE device_id = ? AND idempotency_key = ?
            """,
            (device, idem_key),
        ).fetchone()
        if row is None:
            return _result("missing", device, idem_key, op)
        if row["operation"] != op or row["request_hash"] != body_hash:
            return _result("conflict", device, idem_key, op)
        if row["state"] == "completed":
            return _replay(row)
        conn.execute(
            """
            UPDATE agent_api_commands
            SET state = 'completed', status_code = ?, data_json = ?,
                updated_at = ?, completed_at = ?
            WHERE device_id = ? AND idempotency_key = ?
              AND state = 'in_progress'
            """,
            (http_status, encoded, now, now, device, idem_key),
        )
        return {
            **_result("completed", device, idem_key, op),
            "status_code": http_status,
            "data": data,
        }


def _abandon(
    db_path: Path | None,
    device_id: str,
    key: str,
    operation: str,
    request_hash: str,
) -> bool:
    """Release only an exact matching claim that is still unfinished."""
    identity = _identity(device_id, key, operation, request_hash)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            """
            DELETE FROM agent_api_commands
            WHERE device_id = ? AND idempotency_key = ?
              AND operation = ? AND request_hash = ?
              AND state = 'in_progress'
            """,
            identity,
        )
        return cursor.rowcount > 0


class AgentApiCommandStore:
    """SQLite-backed command receipt store.

    Passing no path keeps the store bound to the current PERSONAI_DATA_DIR,
    which is useful for application startup and isolated tests alike.
    """

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._db_path = Path(db_path) if db_path is not None else None

    def claim(
        self,
        device_id: str,
        key: str,
        operation: str,
        request_hash: str,
    ) -> dict:
        return _claim(
            self._db_path,
            device_id,
            key,
            operation,
            request_hash,
        )

    def complete(
        self,
        device_id: str,
        key: str,
        operation: str,
        request_hash: str,
        status_code: int,
        data: Any,
    ) -> dict:
        return _complete(
            self._db_path,
            device_id,
            key,
            operation,
            request_hash,
            status_code,
            data,
        )

    def abandon(
        self,
        device_id: str,
        key: str,
        operation: str,
        request_hash: str,
    ) -> bool:
        return _abandon(
            self._db_path,
            device_id,
            key,
            operation,
            request_hash,
        )

    def fail(
        self,
        device_id: str,
        key: str,
        operation: str,
        request_hash: str,
    ) -> bool:
        return self.abandon(device_id, key, operation, request_hash)


_default_store = AgentApiCommandStore()


def get_agent_api_command_store() -> AgentApiCommandStore:
    return _default_store


def claim(
    device_id: str,
    key: str,
    operation: str,
    request_hash: str,
) -> dict:
    return _default_store.claim(device_id, key, operation, request_hash)


def complete(
    device_id: str,
    key: str,
    operation: str,
    request_hash: str,
    status_code: int,
    data: Any,
) -> dict:
    return _default_store.complete(
        device_id,
        key,
        operation,
        request_hash,
        status_code,
        data,
    )


def abandon(
    device_id: str,
    key: str,
    operation: str,
    request_hash: str,
) -> bool:
    return _default_store.abandon(device_id, key, operation, request_hash)


def fail(
    device_id: str,
    key: str,
    operation: str,
    request_hash: str,
) -> bool:
    return _default_store.fail(device_id, key, operation, request_hash)

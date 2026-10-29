"""SQLite persistence for multi-agent sessions, turns, and messages."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from personai.common import event_bus
from personai.config import get_personai_dir

_write_lock = threading.Lock()
_read_local = threading.local()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _db_path() -> Path:
    return get_personai_dir() / "agent-sessions.db"


class _ClosingConnection(sqlite3.Connection):
    """Commit or roll back on context exit, then release the file handle."""

    def __exit__(self, exc_type, exc_value, traceback):
        if getattr(_read_local, "connection", None) is self:
            # The outer read_snapshot owns this transaction and file handle.
            return False
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def snapshot_connection() -> Optional[sqlite3.Connection]:
    """Borrow the current thread's read transaction; callers must not close it."""
    return getattr(_read_local, "connection", None)


def _connect() -> sqlite3.Connection:
    shared = getattr(_read_local, "connection", None)
    if shared is not None:
        return shared
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0, factory=_ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS agent_sessions (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            topic TEXT NOT NULL DEFAULT '',
            agent_target_id TEXT NOT NULL DEFAULT '',
            runtime_kind TEXT NOT NULL DEFAULT '',
            provider_session_id TEXT NOT NULL DEFAULT '',
            parent_session_id TEXT NOT NULL DEFAULT '',
            parent_turn_id TEXT NOT NULL DEFAULT '',
            root_session_id TEXT NOT NULL DEFAULT '',
            handoff_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT,
            archived_at TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS agent_harness_specs (
            session_id TEXT PRIMARY KEY,
            spec_json TEXT NOT NULL,
            FOREIGN KEY (session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS agent_session_participants (
            session_id TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            provider_id TEXT NOT NULL DEFAULT '',
            position INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (session_id, agent_id),
            FOREIGN KEY (session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS agent_turns (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            agent_id TEXT NOT NULL DEFAULT '',
            client_submit_id TEXT NOT NULL DEFAULT '',
            retry_of_turn_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            FOREIGN KEY (session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS agent_messages (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            turn_id TEXT,
            version INTEGER NOT NULL,
            agent_id TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL,
            kind TEXT NOT NULL,
            content TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (session_id, version),
            FOREIGN KEY (session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY (turn_id) REFERENCES agent_turns(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS agent_handoffs (
            id TEXT PRIMARY KEY,
            source_session_id TEXT NOT NULL,
            source_turn_id TEXT NOT NULL DEFAULT '',
            target_id TEXT NOT NULL,
            target_session_id TEXT,
            target_turn_id TEXT NOT NULL DEFAULT '',
            client_submit_id TEXT NOT NULL DEFAULT '',
            instruction TEXT NOT NULL,
            context TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT,
            FOREIGN KEY (source_session_id)
                REFERENCES agent_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY (target_session_id)
                REFERENCES agent_sessions(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS agent_shared_resources (
            id TEXT PRIMARY KEY,
            root_session_id TEXT NOT NULL,
            owner_session_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            uri TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            UNIQUE (root_session_id, kind, uri),
            FOREIGN KEY (root_session_id)
                REFERENCES agent_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY (owner_session_id)
                REFERENCES agent_sessions(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS agent_session_commands (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            command_type TEXT NOT NULL,
            target_agent_id TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            client_submit_id TEXT NOT NULL DEFAULT '',
            result_json TEXT NOT NULL DEFAULT '{}',
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            applied_at TEXT,
            FOREIGN KEY (session_id)
                REFERENCES agent_sessions(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS agent_tool_executions (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT NOT NULL UNIQUE,
            session_id TEXT NOT NULL,
            turn_id TEXT,
            call_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            round_number INTEGER NOT NULL,
            status TEXT NOT NULL,
            arguments_json TEXT NOT NULL DEFAULT '{}',
            result_summary TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            executed INTEGER,
            duration_ms INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT,
            FOREIGN KEY (session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY (turn_id) REFERENCES agent_turns(id) ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tool_executions_session
            ON agent_tool_executions(session_id, sequence);
        CREATE INDEX IF NOT EXISTS idx_tool_executions_turn
            ON agent_tool_executions(turn_id, status);

        CREATE TABLE IF NOT EXISTS agent_artifacts (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT NOT NULL UNIQUE,
            session_id TEXT NOT NULL,
            execution_id TEXT NOT NULL,
            workspace_root TEXT NOT NULL,
            path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            verification_json TEXT NOT NULL DEFAULT '{}',
            UNIQUE(execution_id, path),
            FOREIGN KEY (session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY (execution_id) REFERENCES agent_tool_executions(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_artifacts_session ON agent_artifacts(session_id, sequence);

        CREATE TABLE IF NOT EXISTS agent_file_policies (
            session_id TEXT PRIMARY KEY REFERENCES agent_sessions(id) ON DELETE CASCADE,
            root TEXT NOT NULL, mode TEXT NOT NULL, approval TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS agent_permission_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
            turn_id TEXT NOT NULL DEFAULT '', event TEXT NOT NULL, payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );
        CREATE TABLE IF NOT EXISTS agent_file_denials (
            session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
            turn_id TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
            fingerprint TEXT NOT NULL, required_mode TEXT NOT NULL, state TEXT NOT NULL,
            PRIMARY KEY(session_id,turn_id,fingerprint)
        );
        CREATE TABLE IF NOT EXISTS agent_message_attachments (
            message_id TEXT NOT NULL REFERENCES agent_messages(id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL,
            attachment_id TEXT NOT NULL,
            media_type TEXT NOT NULL,
            bytes INTEGER NOT NULL,
            width INTEGER NOT NULL,
            height INTEGER NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            PRIMARY KEY(message_id, ordinal)
        );
        CREATE INDEX IF NOT EXISTS idx_message_attachments_message
            ON agent_message_attachments(message_id, ordinal);

        CREATE INDEX IF NOT EXISTS idx_agent_sessions_status
            ON agent_sessions(status, updated_at);
        CREATE INDEX IF NOT EXISTS idx_agent_messages_session_version
            ON agent_messages(session_id, version);
        CREATE INDEX IF NOT EXISTS idx_agent_handoffs_source
            ON agent_handoffs(source_session_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_agent_handoffs_status
            ON agent_handoffs(status, updated_at);
        CREATE INDEX IF NOT EXISTS idx_agent_resources_root
            ON agent_shared_resources(root_session_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_agent_commands_session
            ON agent_session_commands(session_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_agent_commands_status
            ON agent_session_commands(status, updated_at);
        """
    )
    session_columns = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(agent_sessions)").fetchall()
    }
    for column in (
        "agent_target_id",
        "runtime_kind",
        "provider_session_id",
        "parent_session_id",
        "parent_turn_id",
        "root_session_id",
        "handoff_id",
        "archived_at",  # 归档时间戳；空串 = 未归档
    ):
        if column in session_columns:
            continue
        try:
            conn.execute(
                f"ALTER TABLE agent_sessions "
                f"ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
            )
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    needs_root_backfill = conn.execute(
        "SELECT 1 FROM agent_sessions WHERE root_session_id = '' LIMIT 1"
    ).fetchone()
    if needs_root_backfill is not None:
        conn.execute(
            "UPDATE agent_sessions SET root_session_id = id "
            "WHERE root_session_id = ''"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_sessions_parent "
        "ON agent_sessions(parent_session_id, created_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_sessions_root "
        "ON agent_sessions(root_session_id, created_at)"
    )
    command_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(agent_session_commands)")}
    if "attachments_json" not in command_columns:
        try:
            conn.execute("ALTER TABLE agent_session_commands ADD COLUMN attachments_json TEXT NOT NULL DEFAULT '[]'")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    turn_columns = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(agent_turns)").fetchall()
    }
    if "retry_of_turn_id" not in turn_columns:
        try:
            conn.execute("ALTER TABLE agent_turns ADD COLUMN retry_of_turn_id TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    if "client_submit_id" not in turn_columns:
        try:
            conn.execute(
                "ALTER TABLE agent_turns "
                "ADD COLUMN client_submit_id TEXT NOT NULL DEFAULT ''"
            )
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_turns_client_submit
        ON agent_turns(session_id, client_submit_id)
        WHERE client_submit_id <> ''
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_handoffs_client_submit
        ON agent_handoffs(source_session_id, client_submit_id)
        WHERE client_submit_id <> ''
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_commands_client_submit
        ON agent_session_commands(session_id, client_submit_id)
        WHERE client_submit_id <> ''
        """
    )
    # Schema/data migrations above may open an implicit transaction. Callers
    # such as append_message() intentionally begin their own IMMEDIATE
    # transaction, so hand them a clean connection.
    conn.commit()
    return conn


@contextmanager
def read_snapshot():
    """Reuse one read-only transaction for a group of related queries.

    Nested service reads share the same connection on this thread. Writers on
    other threads still get their own connections; no connection is cached
    beyond the scope. query_only prevents an accidental write inside a read.
    """
    if getattr(_read_local, "connection", None) is not None:
        yield
        return
    conn = _connect()
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")
        _read_local.connection = conn
        yield
    finally:
        _read_local.connection = None
        conn.close()


def _row(row: Optional[sqlite3.Row]) -> Optional[dict]:
    return dict(row) if row is not None else None


def create_session(
    *,
    kind: str,
    title: str = "",
    topic: str = "",
    workspace_id: str = "",
    participants: Optional[Iterable[dict[str, Any]]] = None,
    agent_target_id: str = "",
    runtime_kind: str = "",
    provider_session_id: str = "",
    parent_session_id: str = "",
    parent_turn_id: str = "",
    root_session_id: str = "",
    handoff_id: str = "",
    harness_spec: Optional[dict] = None,
) -> dict:
    session_id = f"agent-session-{uuid.uuid4().hex[:16]}"
    now = _now_iso()
    participant_list = list(participants or [])
    spec_json = (
        json.dumps(harness_spec, ensure_ascii=False, allow_nan=False)
        if harness_spec is not None else None
    )
    normalized_parent_id = str(parent_session_id or "").strip()
    normalized_root_id = str(root_session_id or "").strip()
    if normalized_parent_id and not normalized_root_id:
        parent = get_session(normalized_parent_id)
        if parent is not None:
            normalized_root_id = (
                str(parent.get("root_session_id") or "").strip()
                or normalized_parent_id
            )
    normalized_root_id = normalized_root_id or session_id
    from personai.agent.file_permissions import initial_policy, insert as insert_file_policy
    file_policy = initial_policy(harness_spec, normalized_parent_id)
    with _write_lock, _connect() as conn:
        conn.execute(
            """
            INSERT INTO agent_sessions
                (id, workspace_id, kind, title, topic, agent_target_id,
                 runtime_kind, provider_session_id, parent_session_id,
                 parent_turn_id, root_session_id, handoff_id,
                 status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)
            """,
            (
                session_id,
                str(workspace_id or "").strip(),
                str(kind or "discussion").strip() or "discussion",
                str(title or "").strip(),
                str(topic or "").strip(),
                str(agent_target_id or "").strip(),
                str(runtime_kind or "").strip(),
                str(provider_session_id or "").strip(),
                normalized_parent_id,
                str(parent_turn_id or "").strip(),
                normalized_root_id,
                str(handoff_id or "").strip(),
                now,
                now,
            ),
        )
        insert_file_policy(conn, session_id, file_policy)
        if spec_json is not None:
            conn.execute(
                "INSERT INTO agent_harness_specs (session_id, spec_json) VALUES (?, ?)",
                (session_id, spec_json),
            )
        for index, participant in enumerate(participant_list):
            agent_id = str(participant.get("id") or "").strip()
            if not agent_id:
                continue
            conn.execute(
                """
                INSERT OR REPLACE INTO agent_session_participants
                    (session_id, agent_id, name, provider_id, position)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    agent_id,
                    str(participant.get("name") or "").strip(),
                    str(participant.get("providerId") or "").strip(),
                    index,
                ),
            )
    session = get_session(session_id)
    event_bus.publish(
        "agent.session.created",
        {"session": session, "participants": list_participants(session_id)},
        source="agent_sessions",
    )
    return session or {"id": session_id}


def get_session(session_id: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM agent_sessions WHERE id = ?",
            (str(session_id or "").strip(),),
        ).fetchone()
    return _row(row)


def get_harness_spec(session_id: str) -> Optional[dict]:
    """Immutable launch input saved atomically with its session, if present."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT spec_json FROM agent_harness_specs WHERE session_id = ?",
            (str(session_id or "").strip(),),
        ).fetchone()
    return json.loads(row["spec_json"]) if row is not None else None


def list_recovery_candidates() -> list[dict]:
    """All active records, including hidden records; startup owns the data lock."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM agent_sessions WHERE status IN ('running', 'pausing', 'paused')"
        ).fetchall()
    return [dict(row) for row in rows]


def list_sessions(
    *,
    status: Optional[str] = None,
    kind: Optional[str] = None,
    root_only: bool = False,
    limit: int = 100,
    include_archived: bool = False,
    exclude_conversation_channel: str = '',
    conversation_channel: str = '',
) -> list[dict]:
    """List durable sessions, optionally filtering their saved chat channel."""
    clauses: list[str] = []
    values: list[Any] = []
    if status:
        clauses.append("status = ?")
        values.append(status)
    if kind:
        clauses.append("kind = ?")
        values.append(kind)
    if root_only:
        clauses.append("parent_session_id = ''")
    if not include_archived:
        clauses.append("archived_at = ''")
    if exclude_conversation_channel:
        clauses.append("NOT EXISTS (SELECT 1 FROM agent_harness_specs h "
            "WHERE h.session_id = agent_sessions.id AND "
            "CASE WHEN json_valid(h.spec_json) THEN "
            "json_extract(h.spec_json, '$.conversation.channel') ELSE '' END = ?)")
        values.append(str(exclude_conversation_channel))
    if conversation_channel:
        clauses.append("EXISTS (SELECT 1 FROM agent_harness_specs h "
            "WHERE h.session_id = agent_sessions.id AND "
            "CASE WHEN json_valid(h.spec_json) THEN "
            "json_extract(h.spec_json, '$.conversation.channel') ELSE '' END = ?)")
        values.append(str(conversation_channel))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    values.append(max(1, min(int(limit), 500)))
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM agent_sessions" + where + " ORDER BY created_at DESC LIMIT ?",
            values,
        ).fetchall()
    return [dict(row) for row in rows]


def search_sessions(
    query: str,
    *,
    limit: int = 30,
    include_archived: bool = False,
    search_content: bool = True,
    exclude_conversation_channel: str = '',
) -> list[dict]:
    """Search titles first, then message content, with optional channel exclusion."""
    keyword = str(query or "").strip()
    if not keyword:
        return []
    capped = max(1, min(int(limit), 200))
    like = f"%{keyword}%"
    archived_clause = "" if include_archived else " AND archived_at = ''"
    title_channel_clause = (
        " AND NOT EXISTS (SELECT 1 FROM agent_harness_specs h "
        "WHERE h.session_id = agent_sessions.id AND "
        "CASE WHEN json_valid(h.spec_json) THEN "
        "json_extract(h.spec_json, '$.conversation.channel') ELSE '' END = ?)"
        if exclude_conversation_channel else ""
    )
    title_params = (like, like) + ((str(exclude_conversation_channel),) if exclude_conversation_channel else ()) + (capped,)
    with _connect() as conn:
        title_rows = conn.execute(
            "SELECT * FROM agent_sessions"
            " WHERE (title LIKE ? OR topic LIKE ?)" + archived_clause + title_channel_clause
            + " ORDER BY updated_at DESC LIMIT ?",
            title_params,
        ).fetchall()
        results = [dict(item) for item in title_rows]
        seen = {str(item.get("id") or "") for item in results}

        if search_content and len(results) < capped:
            content_archived_clause = archived_clause.replace("archived_at", "s.archived_at")
            content_channel_clause = (
                " AND NOT EXISTS (SELECT 1 FROM agent_harness_specs h "
                "WHERE h.session_id = s.id AND "
                "CASE WHEN json_valid(h.spec_json) THEN "
                "json_extract(h.spec_json, '$.conversation.channel') ELSE '' END = ?)"
                if exclude_conversation_channel else ""
            )
            content_params = (like,) + ((str(exclude_conversation_channel),) if exclude_conversation_channel else ()) + (capped,)
            content_rows = conn.execute(
                "SELECT s.* FROM agent_sessions s"
                " JOIN agent_messages m ON m.session_id = s.id"
                " WHERE m.content LIKE ?" + content_archived_clause + content_channel_clause
                + " GROUP BY s.id"
                + " ORDER BY s.updated_at DESC LIMIT ?",
                content_params,
            ).fetchall()
            for row in content_rows:
                item = dict(row)
                session_id = str(item.get("id") or "")
                if session_id in seen:
                    continue
                item["matchedIn"] = "content"
                results.append(item)
                seen.add(session_id)
                if len(results) >= capped:
                    break

    for item in results:
        item.setdefault("matchedIn", "title")
    return results[:capped]


def set_session_archived(session_id: str, archived: bool) -> Optional[dict]:
    """归档 / 取消归档一场会话。归档只是打标，数据仍在，可随时恢复。"""
    target = str(session_id or "").strip()
    if not target:
        return None
    stamp = _now_iso() if archived else ""
    with _connect() as conn:
        cursor = conn.execute(
            "UPDATE agent_sessions SET archived_at = ? WHERE id = ?",
            (stamp, target),
        )
        if cursor.rowcount == 0:
            return None
    return get_session(target)


def list_archived_sessions(*, limit: int = 100) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM agent_sessions WHERE archived_at != ''"
            " ORDER BY archived_at DESC LIMIT ?",
            (max(1, min(int(limit), 500)),),
        ).fetchall()
    return [dict(row) for row in rows]


_TERMINAL_STATUSES = ("completed", "failed", "cancelled")


def prune_old_sessions(*, keep_days: int, keep_min: int = 20) -> int:
    """删除「已终结且超过保留期」的会话,返回删除场数。

    本地优先意味着数据只进不出:重度使用数月后 sessions.db 持续膨胀,
    快照与搜索变慢、备份 zip 变大。规则:
    - 只清终态(completed/failed/cancelled);运行中/等输入的永不碰;
    - 无论多旧,最近 keep_min 场终态会话保留(回看最近历史不受影响);
    - keep_days <= 0 表示关闭,一场不删。
    """
    days = int(keep_days)
    if days <= 0:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )
    marks = ",".join("?" for _ in _TERMINAL_STATUSES)
    with _connect() as conn:
        expired = [
            row["id"]
            for row in conn.execute(
                f"SELECT id FROM agent_sessions"
                f" WHERE status IN ({marks}) AND updated_at < ?"
                f" ORDER BY updated_at ASC",
                (*_TERMINAL_STATUSES, cutoff),
            ).fetchall()
        ]
        protected = {
            row["id"]
            for row in conn.execute(
                f"SELECT id FROM agent_sessions WHERE status IN ({marks})"
                f" ORDER BY updated_at DESC LIMIT ?",
                (*_TERMINAL_STATUSES, max(0, int(keep_min))),
            ).fetchall()
        }
    removed = 0
    for session_id in expired:
        if session_id in protected:
            continue
        if delete_session(session_id, forget_memory=False):
            removed += 1
    return removed


def delete_session(session_id: str, *, forget_memory: bool = True) -> bool:
    """永久删除一场会话及其消息/轮次（外键 CASCADE）。不可恢复。"""
    target = str(session_id or "").strip()
    if not target:
        return False
    if forget_memory:
        # Explicit archive deletion also forgets its episodic copies. Automatic
        # history retention keeps memory, which is intended to outlive archives.
        from personai.memory import store as memory_store
        memory_store.forget_session(target)
    with _connect() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        # 子会话先摘除父指针，避免留下悬空引用
        conn.execute(
            "UPDATE agent_sessions SET parent_session_id = '' WHERE parent_session_id = ?",
            (target,),
        )
        conn.execute("DELETE FROM agent_messages WHERE session_id = ?", (target,))
        conn.execute("DELETE FROM agent_turns WHERE session_id = ?", (target,))
        conn.execute(
            "DELETE FROM agent_session_participants WHERE session_id = ?", (target,)
        )
        cursor = conn.execute("DELETE FROM agent_sessions WHERE id = ?", (target,))
    return cursor.rowcount > 0


def list_child_sessions(
    parent_session_id: str,
    *,
    status: Optional[str] = None,
    limit: int = 500,
) -> list[dict]:
    clauses = ["parent_session_id = ?"]
    values: list[Any] = [str(parent_session_id or "").strip()]
    if status:
        clauses.append("status = ?")
        values.append(str(status).strip())
    values.append(max(1, min(int(limit), 500)))
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM agent_sessions WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at ASC, rowid ASC LIMIT ?",
            values,
        ).fetchall()
    return [dict(row) for row in rows]


def list_related_sessions(
    root_session_id: str,
    *,
    limit: int = 500,
) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM agent_sessions
            WHERE root_session_id = ?
            ORDER BY created_at ASC, rowid ASC
            LIMIT ?
            """,
            (
                str(root_session_id or "").strip(),
                max(1, min(int(limit), 500)),
            ),
        ).fetchall()
    return [dict(row) for row in rows]


def list_participants(session_id: str) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT agent_id AS id, name, provider_id AS providerId, position
            FROM agent_session_participants
            WHERE session_id = ?
            ORDER BY position ASC
            """,
            (session_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def start_turn(
    session_id: str,
    agent_id: str = "",
    *,
    client_submit_id: str = "",
    retry_of_turn_id: str = "",
) -> Optional[dict]:
    if get_session(session_id) is None:
        return None
    normalized_submit_id = str(client_submit_id or "").strip()
    turn_id = f"agent-turn-{uuid.uuid4().hex[:16]}"
    now = _now_iso()
    with _write_lock, _connect() as conn:
        if normalized_submit_id:
            existing = conn.execute(
                """
                SELECT * FROM agent_turns
                WHERE session_id = ? AND client_submit_id = ?
                """,
                (session_id, normalized_submit_id),
            ).fetchone()
            if existing is not None:
                return dict(existing)
        if retry_of_turn_id:
            original = conn.execute("SELECT * FROM agent_turns WHERE id=?", (retry_of_turn_id,)).fetchone()
            latest = conn.execute("SELECT id FROM agent_turns WHERE session_id=? ORDER BY rowid DESC LIMIT 1",
                                  (session_id,)).fetchone()
            if (original is None or original["session_id"] != session_id
                    or original["status"] not in {"failed", "cancelled", "interrupted"}
                    or latest is None or latest["id"] != retry_of_turn_id):
                raise ValueError("retry_turn_changed")
        conn.execute(
            """
            INSERT INTO agent_turns
                (id, session_id, agent_id, client_submit_id, retry_of_turn_id, status, started_at)
            VALUES (?, ?, ?, ?, ?, 'running', ?)
            """,
            (
                turn_id,
                session_id,
                str(agent_id or "").strip(),
                normalized_submit_id,
                str(retry_of_turn_id or ""),
                now,
            ),
        )
        conn.execute(
            "UPDATE agent_sessions SET status = 'running', updated_at = ? WHERE id = ?",
            (now, session_id),
        )
    turn = get_turn(turn_id)
    event_bus.publish(
        "agent.turn.started",
        {"sessionId": session_id, "turn": turn},
        source="agent_sessions",
    )
    return turn


def latest_turn(session_id: str) -> Optional[dict]:
    """Newest attempt, including sessions with more than one archive page."""
    with _connect() as conn:
        row = conn.execute("SELECT * FROM agent_turns WHERE session_id=? ORDER BY rowid DESC LIMIT 1",
                           (session_id,)).fetchone()
    return dict(row) if row else None


def get_turn(turn_id: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM agent_turns WHERE id = ?",
            (str(turn_id or "").strip(),),
        ).fetchone()
    return _row(row)


def update_session_runtime(
    session_id: str,
    *,
    agent_target_id: Optional[str] = None,
    runtime_kind: Optional[str] = None,
    provider_session_id: Optional[str] = None,
) -> Optional[dict]:
    """Update durable runtime identity without changing lifecycle status."""
    assignments: list[str] = []
    values: list[Any] = []
    for column, value in (
        ("agent_target_id", agent_target_id),
        ("runtime_kind", runtime_kind),
        ("provider_session_id", provider_session_id),
    ):
        if value is None:
            continue
        assignments.append(f"{column} = ?")
        values.append(str(value or "").strip())
    if not assignments:
        return get_session(session_id)
    assignments.append("updated_at = ?")
    values.append(_now_iso())
    values.append(str(session_id or "").strip())
    with _write_lock, _connect() as conn:
        cursor = conn.execute(
            "UPDATE agent_sessions SET "
            + ", ".join(assignments)
            + " WHERE id = ?",
            values,
        )
        if cursor.rowcount <= 0:
            return None
    return get_session(session_id)


def get_turn_by_client_submit_id(
    session_id: str,
    client_submit_id: str,
) -> Optional[dict]:
    normalized_submit_id = str(client_submit_id or "").strip()
    if not normalized_submit_id:
        return None
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT * FROM agent_turns
            WHERE session_id = ? AND client_submit_id = ?
            """,
            (str(session_id or "").strip(), normalized_submit_id),
        ).fetchone()
    return _row(row)


def finish_turn(turn_id: str, status: str = "completed") -> bool:
    status = str(status or "completed").strip()
    now = _now_iso()
    with _write_lock, _connect() as conn:
        row = conn.execute(
            "SELECT session_id FROM agent_turns WHERE id = ?",
            (turn_id,),
        ).fetchone()
        if row is None:
            return False
        conn.execute(
            "UPDATE agent_turns SET status = ?, completed_at = ? WHERE id = ?",
            (status, now, turn_id),
        )
        conn.execute(
            "UPDATE agent_sessions SET updated_at = ? WHERE id = ?",
            (now, row["session_id"]),
        )
    event_bus.publish(
        "agent.turn.finished",
        {"sessionId": row["session_id"], "turnId": turn_id, "status": status},
        source="agent_sessions",
    )
    return True


def append_message(
    session_id: str,
    *,
    role: str,
    kind: str,
    content: str,
    agent_id: str = "",
    turn_id: Optional[str] = None,
    status: str = "completed",
    attachments: Optional[list] = None,
) -> Optional[dict]:
    if get_session(session_id) is None:
        return None
    message_id = f"agent-message-{uuid.uuid4().hex[:16]}"
    now = _now_iso()
    with _write_lock, _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        version = int(
            conn.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM agent_messages WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
        )
        conn.execute(
            """
            INSERT INTO agent_messages
                (id, session_id, turn_id, version, agent_id, role, kind, content, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                message_id,
                session_id,
                turn_id,
                version,
                str(agent_id or "").strip(),
                str(role or "assistant").strip(),
                str(kind or "message").strip(),
                str(content or ""),
                str(status or "completed").strip(),
                now,
            ),
        )
        conn.execute(
            "UPDATE agent_sessions SET updated_at = ? WHERE id = ?",
            (now, session_id),
        )
        for ordinal, ref in enumerate(_coerce_refs(attachments)):
            conn.execute(
                """
                INSERT OR IGNORE INTO agent_message_attachments
                    (message_id, ordinal, attachment_id, media_type, bytes, width, height, name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    ordinal,
                    ref.attachment_id,
                    ref.media_type,
                    int(ref.bytes),
                    int(ref.width),
                    int(ref.height),
                    str(ref.name or ""),
                ),
            )
        conn.commit()
    message = get_message(message_id)
    event_bus.publish(
        "agent.message.created",
        {"sessionId": session_id, "message": message},
        source="agent_sessions",
    )
    return message


def _coerce_refs(attachments: Optional[list]) -> list:
    """Accept AttachmentRef objects or their JSON form; drop anything malformed."""
    if not attachments:
        return []
    from personai.attachments.store import AttachmentRef

    result = []
    for item in attachments:
        if isinstance(item, AttachmentRef):
            result.append(item)
        elif isinstance(item, dict) and item.get("attachmentId"):
            result.append(AttachmentRef.from_json(item))
    return result


def message_attachments(message_ids: list[str]) -> dict[str, list[dict]]:
    """Attachments for a batch of message ids, keyed by message id."""
    wanted = [str(value or "").strip() for value in (message_ids or [])]
    wanted = [value for value in wanted if value]
    if not wanted:
        return {}
    placeholders = ",".join("?" for _ in wanted)
    with _connect() as conn:
        rows = conn.execute(
            f"""
            SELECT message_id, attachment_id, media_type, bytes, width, height, name
            FROM agent_message_attachments
            WHERE message_id IN ({placeholders})
            ORDER BY message_id ASC, ordinal ASC
            """,
            wanted,
        ).fetchall()
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(str(row["message_id"]), []).append(
            {
                "attachmentId": str(row["attachment_id"]),
                "mediaType": str(row["media_type"]),
                "bytes": int(row["bytes"]),
                "width": int(row["width"]),
                "height": int(row["height"]),
                "name": str(row["name"] or ""),
            }
        )
    return grouped


def _with_attachments(messages: list[dict]) -> list[dict]:
    """Attach image metadata to a list of message dicts (read paths only)."""
    if not messages:
        return messages
    grouped = message_attachments([str(item.get("id") or "") for item in messages])
    if not grouped:
        return messages
    for message in messages:
        found = grouped.get(str(message.get("id") or ""))
        if found:
            message["attachments"] = found
    return messages


def get_message(message_id: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM agent_messages WHERE id = ?",
            (str(message_id or "").strip(),),
        ).fetchone()
    message = _row(row)
    if message:
        _with_attachments([message])
    return message


def list_messages(
    session_id: str,
    *,
    after_version: int = 0,
    limit: int = 100,
) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM agent_messages
            WHERE session_id = ? AND version > ?
            ORDER BY version ASC
            LIMIT ?
            """,
            (
                str(session_id or "").strip(),
                max(0, int(after_version)),
                max(1, min(int(limit), 500)),
            ),
        ).fetchall()
    return _with_attachments([dict(row) for row in rows])


def list_conversation_messages(session_id: str, *, limit: int = 60) -> list[dict]:
    """Latest conversational context, without failed/cancelled attempts or UI receipts.

    Select from the end before applying the limit: a long-running desktop/QQ
    conversation must never get stuck on its first 500 messages. This changes
    only model context, not the durable archive. Non-positive means unlimited.
    """
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT m.* FROM agent_messages m
            LEFT JOIN agent_turns t ON t.id = m.turn_id
            WHERE m.session_id = ? AND m.role IN ('user', 'assistant')
              AND m.kind NOT IN ('error', 'interaction_response')
              AND (t.id IS NULL OR t.status IN ('running', 'completed'))
            ORDER BY m.version DESC LIMIT ?
            """,
            (session_id, int(limit) if int(limit) > 0 else -1),
        ).fetchall()
    return _with_attachments([dict(row) for row in reversed(rows)])


def list_turn_messages(turn_id: str) -> list[dict]:
    """Only persisted user/final reply messages from this turn, in archive order."""
    with _connect() as conn:
        rows = conn.execute('''SELECT * FROM agent_messages WHERE turn_id=?
            AND role IN ('user','assistant') AND kind NOT IN ('error','interaction_response')
            ORDER BY version''', (turn_id,)).fetchall()
    return _with_attachments([dict(row) for row in rows])


def list_completed_conversation_turns(*, after_rowid: int = 0, limit: int = 100) -> list[dict]:
    """Bounded keyset pages for an explicitly requested local memory import."""
    with _connect() as conn:
        rows = conn.execute('''SELECT t.rowid AS cursor,t.id,t.session_id
            FROM agent_turns t JOIN agent_sessions s ON s.id=t.session_id
            JOIN agent_harness_specs h ON h.session_id=s.id
            WHERE t.rowid > ? AND t.status='completed' AND s.parent_session_id=''
            ORDER BY t.rowid LIMIT ?''', (after_rowid, min(200, max(1, limit)))).fetchall()
    return [dict(row) for row in rows]


def latest_error_message(session_id: str) -> Optional[dict]:
    """Read the latest error, including messages beyond the first page."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM agent_messages WHERE session_id = ? AND kind = 'error' "
            "ORDER BY version DESC LIMIT 1",
            (str(session_id or "").strip(),),
        ).fetchone()
    return _row(row)


def finish_session(session_id: str, status: str = "completed") -> bool:
    status = str(status or "completed").strip()
    now = _now_iso()
    with _write_lock, _connect() as conn:
        cursor = conn.execute(
            """
            UPDATE agent_sessions
            SET status = ?, updated_at = ?, completed_at = ?
            WHERE id = ?
            """,
            (status, now, now, session_id),
        )
        changed = cursor.rowcount > 0
    if changed:
        event_bus.publish(
            "agent.session.finished",
            {"sessionId": session_id, "status": status},
            source="agent_sessions",
        )
    return changed


def set_session_status(session_id: str, status: str) -> Optional[dict]:
    """Update a non-terminal lifecycle projection without closing the Session."""
    normalized_id = str(session_id or "").strip()
    normalized_status = str(status or "").strip()
    if not normalized_id or not normalized_status:
        return None
    now = _now_iso()
    with _write_lock, _connect() as conn:
        previous = conn.execute(
            "SELECT status FROM agent_sessions WHERE id = ?",
            (normalized_id,),
        ).fetchone()
        if previous is None:
            return None
        cursor = conn.execute(
            """
            UPDATE agent_sessions
            SET status = ?, updated_at = ?, completed_at = NULL
            WHERE id = ?
            """,
            (normalized_status, now, normalized_id),
        )
        if cursor.rowcount <= 0:
            return None
    session = get_session(normalized_id)
    if str(previous["status"] or "") != normalized_status:
        event_bus.publish(
            "agent.session.status_changed",
            {
                "sessionId": normalized_id,
                "previousStatus": str(previous["status"] or ""),
                "status": normalized_status,
            },
            source="agent_sessions",
        )
    return session


def session_summary(session_id: str, *, limit: int = 50) -> Optional[dict]:
    session = get_session(session_id)
    if session is None:
        return None
    messages = list_messages(session_id, limit=limit)
    latest_version = messages[-1]["version"] if messages else 0
    return {
        "session": session,
        "participants": list_participants(session_id),
        "messages": messages,
        "latestVersion": latest_version,
    }


def message_stats(session_id: str) -> dict:
    """Return exact message count and latest version for one session."""
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS message_count,
                   COALESCE(MAX(version), 0) AS latest_version
            FROM agent_messages
            WHERE session_id = ?
            """,
            (str(session_id or "").strip(),),
        ).fetchone()
    return {
        "messageCount": int(row["message_count"]) if row else 0,
        "latestVersion": int(row["latest_version"]) if row else 0,
    }


def list_turns(
    session_id: str,
    *,
    status: Optional[str] = None,
    limit: int = 100,
) -> list[dict]:
    clauses = ["session_id = ?"]
    values: list[Any] = [str(session_id or "").strip()]
    if status:
        clauses.append("status = ?")
        values.append(str(status).strip())
    values.append(max(1, min(int(limit), 500)))
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM agent_turns WHERE "
            + " AND ".join(clauses)
            + " ORDER BY started_at ASC LIMIT ?",
            values,
        ).fetchall()
    return [dict(row) for row in rows]


def list_active_turns(session_id: str, *, limit: int = 500) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM agent_turns
            WHERE session_id = ?
              AND status IN ('submitted', 'running', 'waiting', 'settling')
            ORDER BY started_at ASC
            LIMIT ?
            """,
            (
                str(session_id or "").strip(),
                max(1, min(int(limit), 500)),
            ),
        ).fetchall()
    return [dict(row) for row in rows]


def session_counts(*, root_only: bool = False, exclude_conversation_channel: str = '') -> dict:
    """Return exact aggregate counts with an optional saved-channel exclusion."""
    clauses = ["parent_session_id = ''"] if root_only else []
    values: list[Any] = []
    if exclude_conversation_channel:
        clauses.append("NOT EXISTS (SELECT 1 FROM agent_harness_specs h "
            "WHERE h.session_id = agent_sessions.id AND "
            "CASE WHEN json_valid(h.spec_json) THEN "
            "json_extract(h.spec_json, '$.conversation.channel') ELSE '' END = ?)")
        values.append(str(exclude_conversation_channel))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with _connect() as conn:
        total = int(conn.execute("SELECT COUNT(*) FROM agent_sessions" + where, values).fetchone()[0])
        status_rows = conn.execute(
            "SELECT status, COUNT(*) AS count FROM agent_sessions" + where + " GROUP BY status", values,
        ).fetchall()
        kind_rows = conn.execute(
            "SELECT kind, COUNT(*) AS count FROM agent_sessions" + where + " GROUP BY kind", values,
        ).fetchall()
    by_status = {str(row["status"]): int(row["count"]) for row in status_rows}
    by_kind = {str(row["kind"]): int(row["count"]) for row in kind_rows}
    return {
        "total": total,
        "running": by_status.get("running", 0),
        "completed": by_status.get("completed", 0),
        "failed": by_status.get("failed", 0),
        "cancelled": by_status.get("cancelled", 0),
        "byStatus": by_status,
        "byKind": by_kind,
    }


def _command_dict(row: Optional[sqlite3.Row | dict]) -> Optional[dict]:
    if row is None:
        return None
    item = dict(row)
    raw_attachments = item.pop("attachments_json", "[]")
    attachments = json.loads(raw_attachments)
    if attachments:
        item["attachments"] = attachments
    raw_result = item.pop("result_json", "{}")
    try:
        result = json.loads(raw_result)
    except (TypeError, json.JSONDecodeError):
        result = {}
    item["result"] = result if isinstance(result, dict) else {}
    return item


def create_session_command(
    session_id: str,
    command_type: str,
    *,
    target_agent_id: str = "",
    content: str = "",
    client_submit_id: str = "",
    session_status: str = "",
    attachments: Optional[list] = None,
) -> dict:
    normalized_session_id = str(session_id or "").strip()
    normalized_type = str(command_type or "").strip()
    normalized_submit_id = str(client_submit_id or "").strip()
    normalized_status = str(session_status or "").strip()
    if get_session(normalized_session_id) is None:
        raise ValueError(f"unknown command session: {normalized_session_id}")
    if not normalized_type:
        raise ValueError("command_type must not be empty")
    command_id = f"agent-command-{uuid.uuid4().hex[:16]}"
    now = _now_iso()
    previous_status = ""
    with _write_lock, _connect() as conn:
        if normalized_submit_id:
            existing = conn.execute(
                """
                SELECT * FROM agent_session_commands
                WHERE session_id = ? AND client_submit_id = ?
                """,
                (normalized_session_id, normalized_submit_id),
            ).fetchone()
            if existing is not None:
                command = _command_dict(existing) or {}
                command["duplicate"] = True
                return command
        if normalized_status:
            session_row = conn.execute(
                "SELECT status FROM agent_sessions WHERE id = ?",
                (normalized_session_id,),
            ).fetchone()
            previous_status = (
                str(session_row["status"] or "") if session_row is not None else ""
            )
        conn.execute(
            """
            INSERT INTO agent_session_commands
                (id, session_id, command_type, target_agent_id, content,
                 status, client_submit_id, result_json, error,
                 created_at, updated_at, attachments_json)
            VALUES (?, ?, ?, ?, ?, 'pending', ?, '{}', '', ?, ?, ?)
            """,
            (
                command_id,
                normalized_session_id,
                normalized_type,
                str(target_agent_id or "").strip(),
                str(content or ""),
                normalized_submit_id,
                now,
                now,
                json.dumps([ref.to_json() for ref in _coerce_refs(attachments)], ensure_ascii=False),
            ),
        )
        if normalized_status:
            conn.execute(
                """
                UPDATE agent_sessions
                SET status = ?, updated_at = ?, completed_at = NULL
                WHERE id = ?
                """,
                (normalized_status, now, normalized_session_id),
            )
        else:
            conn.execute(
                "UPDATE agent_sessions SET updated_at = ? WHERE id = ?",
                (now, normalized_session_id),
            )
    command = get_session_command(command_id) or {"id": command_id}
    command["duplicate"] = False
    event_bus.publish(
        "agent.command.created",
        {"sessionId": normalized_session_id, "command": command},
        source="agent_sessions",
    )
    if normalized_status and previous_status != normalized_status:
        event_bus.publish(
            "agent.session.status_changed",
            {
                "sessionId": normalized_session_id,
                "previousStatus": previous_status,
                "status": normalized_status,
            },
            source="agent_sessions",
        )
    return command


def get_session_command(command_id: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM agent_session_commands WHERE id = ?",
            (str(command_id or "").strip(),),
        ).fetchone()
    return _command_dict(row)


def get_session_command_by_client_submit_id(
    session_id: str,
    client_submit_id: str,
) -> Optional[dict]:
    normalized_submit_id = str(client_submit_id or "").strip()
    if not normalized_submit_id:
        return None
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT * FROM agent_session_commands
            WHERE session_id = ? AND client_submit_id = ?
            """,
            (str(session_id or "").strip(), normalized_submit_id),
        ).fetchone()
    return _command_dict(row)


def list_session_commands(
    session_id: str,
    *,
    status: Optional[str] = None,
    statuses: Optional[Iterable[str]] = None,
    limit: int = 100,
) -> list[dict]:
    clauses = ["session_id = ?"]
    values: list[Any] = [str(session_id or "").strip()]
    if status:
        clauses.append("status = ?")
        values.append(str(status).strip())
    if statuses is not None:
        selected = tuple(str(item).strip() for item in statuses if str(item).strip())
        if not selected:
            return []
        clauses.append("status IN (" + ",".join("?" for _ in selected) + ")")
        values.extend(selected)
    values.append(max(1, min(int(limit), 500)))
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM agent_session_commands WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at ASC, rowid ASC LIMIT ?",
            values,
        ).fetchall()
    return [
        item
        for item in (_command_dict(row) for row in rows)
        if item is not None
    ]


def claim_session_commands(
    session_id: str,
    *,
    statuses: Iterable[str] = ("pending",),
    limit: int = 50,
) -> list[dict]:
    normalized_statuses = [
        str(item or "").strip()
        for item in statuses
        if str(item or "").strip()
    ]
    if not normalized_statuses:
        return []
    placeholders = ", ".join("?" for _item in normalized_statuses)
    now = _now_iso()
    normalized_session_id = str(session_id or "").strip()
    safe_limit = max(1, min(int(limit), 500))
    claimed: list[dict] = []
    with _write_lock, _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """
            SELECT * FROM agent_session_commands
            WHERE session_id = ?
              AND status IN ("""
            + placeholders
            + """)
            ORDER BY created_at ASC, rowid ASC
            LIMIT ?
            """,
            [normalized_session_id, *normalized_statuses, safe_limit],
        ).fetchall()
        for row in rows:
            command_id = str(row["id"] or "")
            cursor = conn.execute(
                """
                UPDATE agent_session_commands
                SET status = 'processing', updated_at = ?
                WHERE id = ? AND status IN ("""
                + placeholders
                + ")",
                [now, command_id, *normalized_statuses],
            )
            if cursor.rowcount <= 0:
                continue
            updated = conn.execute(
                "SELECT * FROM agent_session_commands WHERE id = ?",
                (command_id,),
            ).fetchone()
            command = _command_dict(updated)
            if command is not None:
                claimed.append(command)
        conn.commit()
    for command in claimed:
        event_bus.publish(
            "agent.command.updated",
            {"sessionId": normalized_session_id, "command": command},
            source="agent_sessions",
        )
    return claimed


def update_session_command(
    command_id: str,
    *,
    status: Optional[str] = None,
    result: Optional[dict[str, Any]] = None,
    error: Optional[str] = None,
) -> Optional[dict]:
    normalized_id = str(command_id or "").strip()
    assignments: list[str] = []
    values: list[Any] = []
    normalized_status = str(status or "").strip() if status is not None else ""
    now = _now_iso()
    if status is not None:
        assignments.append("status = ?")
        values.append(normalized_status or "failed")
        if normalized_status in {"completed", "failed", "cancelled"}:
            assignments.append("applied_at = ?")
            values.append(now)
    if result is not None:
        assignments.append("result_json = ?")
        values.append(
            json.dumps(
                dict(result),
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
    if error is not None:
        assignments.append("error = ?")
        values.append(str(error or ""))
    if not assignments:
        return get_session_command(normalized_id)
    assignments.append("updated_at = ?")
    values.append(now)
    values.append(normalized_id)
    with _write_lock, _connect() as conn:
        cursor = conn.execute(
            "UPDATE agent_session_commands SET "
            + ", ".join(assignments)
            + " WHERE id = ?",
            values,
        )
        if cursor.rowcount <= 0:
            return None
    command = get_session_command(normalized_id)
    if command is not None:
        event_bus.publish(
            "agent.command.updated",
            {
                "sessionId": str(command.get("session_id") or ""),
                "command": command,
            },
            source="agent_sessions",
        )
    return command


def session_command_stats(session_id: str) -> dict:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT status, COUNT(*) AS count
            FROM agent_session_commands
            WHERE session_id = ?
            GROUP BY status
            """,
            (str(session_id or "").strip(),),
        ).fetchall()
    by_status = {str(row["status"]): int(row["count"]) for row in rows}
    return {
        "total": sum(by_status.values()),
        "pending": by_status.get("pending", 0),
        "processing": by_status.get("processing", 0),
        "completed": by_status.get("completed", 0),
        "failed": by_status.get("failed", 0),
        "cancelled": by_status.get("cancelled", 0),
        "byStatus": by_status,
    }


def fail_active_session_commands(
    session_id: str,
    *,
    status: str = "failed",
    error: str = "",
) -> list[dict]:
    commands = [
        command
        for command in list_session_commands(session_id, limit=500)
        if str(command.get("status") or "") in {"pending", "processing"}
    ]
    updated: list[dict] = []
    for command in commands:
        item = update_session_command(
            str(command.get("id") or ""),
            status=status,
            error=error,
        )
        if item is not None:
            updated.append(item)
    return updated


# ---- durable handoffs -------------------------------------------------------

def create_handoff(
    source_session_id: str,
    target_id: str,
    instruction: str,
    *,
    source_turn_id: str = "",
    context: str = "",
    client_submit_id: str = "",
) -> dict:
    source_id = str(source_session_id or "").strip()
    normalized_target_id = str(target_id or "").strip()
    normalized_instruction = str(instruction or "").strip()
    normalized_submit_id = str(client_submit_id or "").strip()
    if get_session(source_id) is None:
        raise ValueError(f"unknown source session: {source_id}")
    if not normalized_target_id:
        raise ValueError("handoff target_id must not be empty")
    if not normalized_instruction:
        raise ValueError("handoff instruction must not be empty")
    handoff_id = f"agent-handoff-{uuid.uuid4().hex[:16]}"
    now = _now_iso()
    with _write_lock, _connect() as conn:
        if normalized_submit_id:
            existing = conn.execute(
                """
                SELECT * FROM agent_handoffs
                WHERE source_session_id = ? AND client_submit_id = ?
                """,
                (source_id, normalized_submit_id),
            ).fetchone()
            if existing is not None:
                return dict(existing)
        conn.execute(
            """
            INSERT INTO agent_handoffs
                (id, source_session_id, source_turn_id, target_id,
                 client_submit_id, instruction, context, status,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                handoff_id,
                source_id,
                str(source_turn_id or "").strip(),
                normalized_target_id,
                normalized_submit_id,
                normalized_instruction,
                str(context or ""),
                now,
                now,
            ),
        )
    handoff = get_handoff(handoff_id) or {"id": handoff_id}
    event_bus.publish(
        "agent.handoff.created",
        {"sessionId": source_id, "handoff": handoff},
        source="agent_sessions",
    )
    return handoff


def get_handoff(handoff_id: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM agent_handoffs WHERE id = ?",
            (str(handoff_id or "").strip(),),
        ).fetchone()
    return _row(row)


def get_handoff_by_client_submit_id(
    source_session_id: str,
    client_submit_id: str,
) -> Optional[dict]:
    normalized_submit_id = str(client_submit_id or "").strip()
    if not normalized_submit_id:
        return None
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT * FROM agent_handoffs
            WHERE source_session_id = ? AND client_submit_id = ?
            """,
            (
                str(source_session_id or "").strip(),
                normalized_submit_id,
            ),
        ).fetchone()
    return _row(row)


def update_handoff(
    handoff_id: str,
    *,
    status: Optional[str] = None,
    target_session_id: Optional[str] = None,
    target_turn_id: Optional[str] = None,
    error: Optional[str] = None,
) -> Optional[dict]:
    assignments: list[str] = []
    values: list[Any] = []
    if status is not None:
        normalized_status = str(status or "failed").strip()
        assignments.append("status = ?")
        values.append(normalized_status)
        if normalized_status in {"completed", "failed", "cancelled"}:
            assignments.append("completed_at = ?")
            values.append(_now_iso())
    if target_session_id is not None:
        assignments.append("target_session_id = ?")
        normalized_session_id = str(target_session_id or "").strip()
        values.append(normalized_session_id or None)
    if target_turn_id is not None:
        assignments.append("target_turn_id = ?")
        values.append(str(target_turn_id or "").strip())
    if error is not None:
        assignments.append("error = ?")
        values.append(str(error or ""))
    if not assignments:
        return get_handoff(handoff_id)
    assignments.append("updated_at = ?")
    values.append(_now_iso())
    values.append(str(handoff_id or "").strip())
    with _write_lock, _connect() as conn:
        cursor = conn.execute(
            "UPDATE agent_handoffs SET "
            + ", ".join(assignments)
            + " WHERE id = ?",
            values,
        )
        if cursor.rowcount <= 0:
            return None
    handoff = get_handoff(handoff_id)
    if handoff is not None:
        event_bus.publish(
            "agent.handoff.updated",
            {
                "sessionId": handoff["source_session_id"],
                "handoff": handoff,
            },
            source="agent_sessions",
        )
    return handoff


def list_handoffs(
    *,
    source_session_id: str = "",
    root_session_id: str = "",
    status: Optional[str] = None,
    limit: int = 100,
) -> list[dict]:
    clauses: list[str] = []
    values: list[Any] = []
    join = ""
    if source_session_id:
        clauses.append("h.source_session_id = ?")
        values.append(str(source_session_id).strip())
    if root_session_id:
        join = " JOIN agent_sessions s ON s.id = h.source_session_id"
        clauses.append("s.root_session_id = ?")
        values.append(str(root_session_id).strip())
    if status:
        clauses.append("h.status = ?")
        values.append(str(status).strip())
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    values.append(max(1, min(int(limit), 500)))
    with _connect() as conn:
        rows = conn.execute(
            "SELECT h.* FROM agent_handoffs h"
            + join
            + where
            + " ORDER BY h.created_at ASC, h.rowid ASC LIMIT ?",
            values,
        ).fetchall()
    return [dict(row) for row in rows]


# ---- shared workspace resources -------------------------------------------

def _resource_dict(row: Optional[sqlite3.Row | dict]) -> Optional[dict]:
    if row is None:
        return None
    item = dict(row)
    raw_metadata = item.pop("metadata_json", "{}")
    try:
        metadata = json.loads(raw_metadata)
    except (TypeError, json.JSONDecodeError):
        metadata = {}
    item["metadata"] = metadata if isinstance(metadata, dict) else {}
    return item


def share_resource(
    owner_session_id: str,
    *,
    kind: str,
    uri: str,
    label: str = "",
    metadata: Optional[dict[str, Any]] = None,
    root_session_id: str = "",
) -> dict:
    owner_id = str(owner_session_id or "").strip()
    owner = get_session(owner_id)
    if owner is None:
        raise ValueError(f"unknown resource owner session: {owner_id}")
    normalized_kind = str(kind or "").strip()
    normalized_uri = str(uri or "").strip()
    if not normalized_kind:
        raise ValueError("resource kind must not be empty")
    if not normalized_uri:
        raise ValueError("resource uri must not be empty")
    root_id = (
        str(root_session_id or "").strip()
        or str(owner.get("root_session_id") or "").strip()
        or owner_id
    )
    if get_session(root_id) is None:
        raise ValueError(f"unknown resource root session: {root_id}")
    resource_id = f"agent-resource-{uuid.uuid4().hex[:16]}"
    now = _now_iso()
    encoded_metadata = json.dumps(
        dict(metadata or {}),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    with _write_lock, _connect() as conn:
        existing = conn.execute(
            """
            SELECT * FROM agent_shared_resources
            WHERE root_session_id = ? AND kind = ? AND uri = ?
            """,
            (root_id, normalized_kind, normalized_uri),
        ).fetchone()
        if existing is not None:
            return _resource_dict(existing) or {}
        conn.execute(
            """
            INSERT INTO agent_shared_resources
                (id, root_session_id, owner_session_id, kind, uri,
                 label, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                resource_id,
                root_id,
                owner_id,
                normalized_kind,
                normalized_uri,
                str(label or "").strip(),
                encoded_metadata,
                now,
            ),
        )
    resource = get_shared_resource(resource_id) or {"id": resource_id}
    event_bus.publish(
        "agent.resource.shared",
        {
            "sessionId": owner_id,
            "rootSessionId": root_id,
            "resource": resource,
        },
        source="agent_sessions",
    )
    return resource


def get_shared_resource(resource_id: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM agent_shared_resources WHERE id = ?",
            (str(resource_id or "").strip(),),
        ).fetchone()
    return _resource_dict(row)


def list_shared_resources(
    *,
    session_id: str = "",
    root_session_id: str = "",
    kind: Optional[str] = None,
    limit: int = 500,
) -> list[dict]:
    root_id = str(root_session_id or "").strip()
    if not root_id and session_id:
        session = get_session(session_id)
        if session is None:
            return []
        root_id = (
            str(session.get("root_session_id") or "").strip()
            or str(session.get("id") or "")
        )
    clauses: list[str] = []
    values: list[Any] = []
    if root_id:
        clauses.append("root_session_id = ?")
        values.append(root_id)
    if kind:
        clauses.append("kind = ?")
        values.append(str(kind).strip())
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    values.append(max(1, min(int(limit), 500)))
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM agent_shared_resources"
            + where
            + " ORDER BY created_at ASC, rowid ASC LIMIT ?",
            values,
        ).fetchall()
    return [
        item
        for item in (_resource_dict(row) for row in rows)
        if item is not None
    ]

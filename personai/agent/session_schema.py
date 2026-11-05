"""Idempotent session database schema and migrations, separated from queries."""
import sqlite3


def initialize(conn):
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
    policy_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(agent_file_policies)")}
    if 'network_blocked' not in policy_columns:
        try:
            conn.execute("ALTER TABLE agent_file_policies ADD COLUMN network_blocked INTEGER NOT NULL DEFAULT 1")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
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

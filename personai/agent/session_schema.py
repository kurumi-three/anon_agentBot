"""Idempotent session database schema and migrations, separated from queries."""
import json
import sqlite3
from pathlib import PureWindowsPath

# PRAGMA user_version marks one-off data migrations that must run once only.
_PRESUMED_BLOCKS_RELEASED = 1
_EXECUTION_TRACE_ADDED = 4
_FILE_TOOLS = ("read_file", "list_files", "search_workspace", "search_study", "import_study_material",
               "save_document", "write_file", "edit_file")


def _outside_root(arguments_json: str, root: str) -> bool:
    """Whether a file-tool call may have reached beyond the session root.

    Returns False only when the path is provably inside: a plain relative path
    (no drive, no leading separator), or a full path (drive and root) under
    the session root. Everything else counts as possibly outside and keeps the
    block: '..', a rooted path without a drive (``\\outside`` is the root of
    the current drive), a drive-relative path (``D:outside``), a UNC or device
    path, and an unreadable record. Paths are only compared, never resolved.
    """
    try:
        path = str(json.loads(arguments_json or "{}").get("path") or "")
    except (ValueError, AttributeError):
        return True  # unreadable record: keep the block
    if ".." in path.replace("\\", "/").split("/"):
        return True
    candidate = PureWindowsPath(path)
    if not candidate.drive and not candidate.root:
        return False  # plain relative: resolved under the session root
    if not (candidate.drive and candidate.root) or candidate.drive.startswith("\\\\"):
        return True  # rooted without a drive, drive-relative, UNC or device
    try:
        candidate.relative_to(PureWindowsPath(root))
        return False
    except ValueError:
        return True


def _release_presumed_network_blocks(conn) -> None:
    """Undo the 11-05 migration default for sessions with no evidence.

    Adding ``network_blocked`` gave every existing session the value 1,
    presuming each had once read the whole computer. Only release a block
    when the session shows none of that: still at revision 1 (never changed
    by ``block_network``, which bumps the revision, nor by a preset change),
    not in full access, no permission event at all, no child session, and no
    file-tool call outside its own root. Anything else keeps its block. Runs
    once, marked by ``PRAGMA user_version``.
    """
    if conn.execute("PRAGMA user_version").fetchone()[0] >= _PRESUMED_BLOCKS_RELEASED:
        return
    candidates = conn.execute(
        """SELECT p.session_id, p.root FROM agent_file_policies p JOIN agent_sessions s ON s.id = p.session_id
           WHERE p.network_blocked = 1 AND p.revision = 1 AND p.mode <> 'danger-full-access'
             AND s.parent_session_id = ''
             AND NOT EXISTS (SELECT 1 FROM agent_permission_events e WHERE e.session_id = p.session_id)"""
    ).fetchall()
    placeholders = ",".join("?" * len(_FILE_TOOLS))
    for row in candidates:
        calls = conn.execute(
            f"SELECT arguments_json FROM agent_tool_executions WHERE session_id = ? AND tool_name IN ({placeholders})",
            (row["session_id"], *_FILE_TOOLS),
        ).fetchall()
        if any(_outside_root(call["arguments_json"], row["root"]) for call in calls):
            continue
        conn.execute(
            "UPDATE agent_file_policies SET network_blocked = 0, revision = revision + 1 "
            "WHERE session_id = ? AND network_blocked = 1 AND revision = 1",
            (row["session_id"],),
        )
    conn.execute(f"PRAGMA user_version = {_PRESUMED_BLOCKS_RELEASED}")


_TURN_EVENTS_SCHEMA = """CREATE TABLE agent_turn_events (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL CHECK (event_type IN (
        'turn/start', 'step/start', 'tool_call', 'tool_result', 'turn/end', 'context/compacted',
        'phase/start', 'phase/end', 'output/first'
    )),
    created_at TEXT NOT NULL,
    step INTEGER,
    execution_id TEXT,
    data_json TEXT NOT NULL
)"""

_TURN_EVENT_INDEXES = (
    "CREATE INDEX idx_agent_turn_events_turn ON agent_turn_events(turn_id, sequence)",
    """CREATE UNIQUE INDEX idx_agent_turn_events_execution
       ON agent_turn_events(turn_id, execution_id, event_type) WHERE execution_id IS NOT NULL""",
    """CREATE UNIQUE INDEX idx_agent_turn_events_lifecycle ON agent_turn_events(turn_id, event_type)
       WHERE event_type IN ('turn/start', 'turn/end', 'context/compacted', 'output/first')""",
)


_CONTEXT_CHECKPOINTS_SCHEMA = """CREATE TABLE agent_context_checkpoints (
    event_sequence INTEGER PRIMARY KEY REFERENCES agent_turn_events(sequence) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    through_version INTEGER NOT NULL CHECK (through_version > 0),
    summary TEXT NOT NULL CHECK (length(summary) BETWEEN 1 AND 4000),
    UNIQUE(session_id, through_version)
)"""


def _upgrade_turn_events(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] >= _EXECUTION_TRACE_ADDED:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] < _EXECUTION_TRACE_ADDED:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                "('agent_turn_events', 'agent_context_checkpoints')"
            )}
            has_checkpoints = 'agent_context_checkpoints' in tables
            has_events = 'agent_turn_events' in tables
            if has_checkpoints:
                conn.execute("ALTER TABLE agent_context_checkpoints RENAME TO old_context_checkpoints")
            if has_events:
                conn.execute("ALTER TABLE agent_turn_events RENAME TO old_turn_events")

            conn.execute(_TURN_EVENTS_SCHEMA)
            conn.execute(_CONTEXT_CHECKPOINTS_SCHEMA)
            if has_events:
                conn.execute("INSERT INTO agent_turn_events SELECT * FROM old_turn_events")
                # Keep issued cursors monotonic, even after their rows were deleted.
                if conn.execute("SELECT 1 FROM sqlite_sequence WHERE name='agent_turn_events'").fetchone() is None:
                    conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('agent_turn_events', 0)")
                conn.execute("""UPDATE sqlite_sequence SET seq=max(seq, coalesce(
                    (SELECT seq FROM sqlite_sequence WHERE name='old_turn_events'), 0))
                    WHERE name='agent_turn_events'""")
            if has_checkpoints:
                conn.execute("INSERT INTO agent_context_checkpoints SELECT * FROM old_context_checkpoints")
                conn.execute("DROP TABLE old_context_checkpoints")
            if has_events:
                conn.execute("DROP TABLE old_turn_events")
            for index in _TURN_EVENT_INDEXES:
                conn.execute(index)
            conn.execute(f"PRAGMA user_version = {_EXECUTION_TRACE_ADDED}")
    except Exception:
        conn.rollback()
        raise
    conn.commit()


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

        CREATE INDEX IF NOT EXISTS idx_agent_sessions_workspace_created
            ON agent_sessions(workspace_id, created_at);

        CREATE TABLE IF NOT EXISTS agent_model_routes (
            session_id TEXT PRIMARY KEY REFERENCES agent_sessions(id) ON DELETE CASCADE,
            provider_id TEXT NOT NULL, signature TEXT NOT NULL, reason TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS agent_context_origins (
            session_id TEXT PRIMARY KEY REFERENCES agent_sessions(id) ON DELETE CASCADE,
            through_version INTEGER NOT NULL CHECK (through_version >= 0)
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

        CREATE TABLE IF NOT EXISTS agent_file_changes (
            id INTEGER PRIMARY KEY,
            turn_id TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
            root TEXT NOT NULL, path TEXT NOT NULL, path_key TEXT NOT NULL,
            original BLOB, written BLOB, pending BLOB,
            mixed INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'applied',
            UNIQUE(turn_id, path_key)
        );

        CREATE TABLE IF NOT EXISTS agent_file_syntax (
            change_id INTEGER PRIMARY KEY REFERENCES agent_file_changes(id) ON DELETE CASCADE,
            status TEXT NOT NULL, line INTEGER, message TEXT NOT NULL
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

        CREATE TABLE IF NOT EXISTS agent_startup_continuations (
            session_id TEXT PRIMARY KEY REFERENCES agent_sessions(id) ON DELETE CASCADE,
            source_turn_id TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
            state TEXT NOT NULL DEFAULT 'pending',
            reason TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS agent_tool_fingerprints (
            execution_id TEXT PRIMARY KEY REFERENCES agent_tool_executions(id) ON DELETE CASCADE,
            fingerprint TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS agent_command_jobs (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
            turn_id TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
            cwd TEXT NOT NULL, status TEXT NOT NULL, output TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_command_jobs_session ON agent_command_jobs(session_id);
        CREATE TABLE IF NOT EXISTS agent_command_outputs (
            execution_id TEXT PRIMARY KEY REFERENCES agent_tool_executions(id) ON DELETE CASCADE,
            output TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS agent_turn_thoughts (
            turn_id TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
            session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
            round_number INTEGER NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (turn_id, round_number)
        );
        CREATE INDEX IF NOT EXISTS idx_turn_thoughts_session
            ON agent_turn_thoughts(session_id, created_at);

        CREATE TABLE IF NOT EXISTS agent_turn_widgets (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
            turn_id TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
            round_number INTEGER NOT NULL DEFAULT 0,
            title TEXT NOT NULL,
            html TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_turn_widgets_session
            ON agent_turn_widgets(session_id, created_at);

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
            description TEXT NOT NULL DEFAULT '',
            presented INTEGER NOT NULL DEFAULT 0,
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
        CREATE TABLE IF NOT EXISTS agent_approval_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT REFERENCES agent_sessions(id) ON DELETE CASCADE,
            root TEXT NOT NULL,
            directory TEXT NOT NULL,
            tool TEXT NOT NULL,
            effect TEXT NOT NULL CHECK (effect IN ('allow', 'ask', 'deny')),
            revision INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_approval_rules_scope
            ON agent_approval_rules(root, directory, tool, COALESCE(session_id, ''));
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
    artifact_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(agent_artifacts)")}
    if "description" not in artifact_columns:
        try:
            conn.execute("ALTER TABLE agent_artifacts ADD COLUMN description TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    if "presented" not in artifact_columns:
        try:
            conn.execute("ALTER TABLE agent_artifacts ADD COLUMN presented INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    session_columns = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(agent_sessions)").fetchall()
    }
    if 'reasoning_revision' not in session_columns:
        try:
            conn.execute("ALTER TABLE agent_sessions ADD COLUMN reasoning_revision INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    for column in (
        "agent_target_id",
        "runtime_kind",
        "provider_session_id",
        "parent_session_id",
        "parent_turn_id",
        "root_session_id",
        "handoff_id",
        "reasoning_effort",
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
    if "delivery" not in command_columns:
        try:
            conn.execute("ALTER TABLE agent_session_commands ADD COLUMN delivery TEXT NOT NULL DEFAULT 'queue'")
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
    # Data migrations last: they read columns the schema steps above add.
    _release_presumed_network_blocks(conn)
    # Schema/data migrations above may open an implicit transaction. Callers
    # such as append_message() intentionally begin their own IMMEDIATE
    # transaction, so hand them a clean connection.
    conn.commit()
    _upgrade_turn_events(conn)

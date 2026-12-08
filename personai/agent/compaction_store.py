"""Append-only model history checkpoints in the existing session database."""
from __future__ import annotations

from dataclasses import dataclass
import uuid


@dataclass(frozen=True)
class Checkpoint:
    through_version: int
    summary: str


def _latest(conn, session_id: str) -> Checkpoint | None:
    row = conn.execute("""SELECT through_version, summary FROM agent_context_checkpoints
        WHERE session_id=? ORDER BY through_version DESC LIMIT 1""", (session_id,)).fetchone()
    if row is not None:
        return Checkpoint(row["through_version"], row["summary"])
    origin = conn.execute("SELECT through_version FROM agent_context_origins WHERE session_id=?",
                          (session_id,)).fetchone()
    return Checkpoint(origin["through_version"], "") if origin is not None else None


def latest_summary(session_id: str) -> str:
    """Latest durable chat summary for the desktop conversation view."""
    from personai.agent import sessions

    with sessions._connect() as conn:
        checkpoint = _latest(conn, session_id)
        return checkpoint.summary if checkpoint else ""


def _messages_after(conn, session_id, turn_id, through_version, limit):
    return conn.execute("""SELECT m.*, t.status AS turn_status FROM agent_messages m
        LEFT JOIN agent_turns t ON t.id=m.turn_id
        WHERE m.session_id=? AND m.version>? AND m.role IN ('user', 'assistant')
          AND m.kind NOT IN ('error', 'interaction_response')
          AND (t.status='completed' OR t.id IS NULL OR t.id=?)
        ORDER BY m.version LIMIT ?""", (session_id, through_version, turn_id, limit + 1)).fetchall()


def _legacy_origin(session_id: str, limit: int) -> int:
    if limit <= 0:
        return 0
    from personai.agent.sessions import list_conversation_messages

    recent = list_conversation_messages(session_id, limit=limit + 1)
    clipped = len(recent) > limit
    origin = recent[0]["version"] if clipped else 0
    # Legacy assembly also drops a leading assistant reply cut away from its input.
    for row in recent[int(clipped):]:
        if row["role"] == "user" and (row["content"] or row.get("attachments")):
            break
        origin = row["version"]
    return origin


def snapshot(session_id: str, turn_id: str, *, limit: int,
             legacy_limit: int | None) -> tuple[Checkpoint, list[dict]] | None:
    from personai.agent import sessions

    # Read again after pinning the origin, so competing requests agree on one boundary.
    for attempt in range(2):
        with sessions.read_snapshot(), sessions._connect() as conn:
            owner = conn.execute("""SELECT 1 FROM agent_turns t JOIN agent_sessions s ON s.id=t.session_id
                WHERE t.id=? AND t.session_id=? AND t.status='running' AND s.kind IN ('chat', 'task')
                  AND s.parent_session_id=''""", (turn_id, session_id)).fetchone()
            if owner is None:
                return None
            checkpoint = _latest(conn, session_id)
            if checkpoint is not None and (checkpoint.summary or legacy_limit is not None):
                records = _messages_after(conn, session_id, turn_id, checkpoint.through_version, limit)
                if len(records) > limit:
                    return None
                return checkpoint, sessions._with_attachments([dict(row) for row in records])
            if legacy_limit is None or attempt:
                return None
            origin = _legacy_origin(session_id, legacy_limit)
        with sessions._write_lock, sessions._connect() as conn:
            conn.execute("""INSERT OR IGNORE INTO agent_context_origins (session_id, through_version)
                SELECT ?, ? WHERE EXISTS (SELECT 1 FROM agent_turns
                    WHERE id=? AND session_id=? AND status='running')""", (session_id, origin, turn_id, session_id))
    return None


def commit(session_id: str, turn_id: str, previous: int, checkpoint: Checkpoint, *,
           before_tokens: int, after_tokens: int, trigger_tokens: int, stopped) -> bool:
    from personai.agent import sessions, turn_journal

    if stopped() or checkpoint.through_version <= previous:
        return False
    with sessions._write_lock, sessions._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if stopped() or (current := _latest(conn, session_id)) is None or current.through_version != previous:
            return False
        eligible = conn.execute("""SELECT 1 FROM agent_turns current JOIN agent_messages m ON m.session_id=current.session_id
            JOIN agent_turns source ON source.id=m.turn_id AND source.session_id=m.session_id
            WHERE current.id=? AND current.session_id=? AND current.status='running'
              AND source.status='completed' AND m.role='assistant' AND m.version=?
              AND NOT EXISTS (SELECT 1 FROM agent_turn_events WHERE turn_id=? AND event_type='context/compacted')""",
            (turn_id, session_id, checkpoint.through_version, turn_id)).fetchone()
        if eligible is None or stopped():
            return False
        sequence = turn_journal.append(conn, turn_id, "context/compacted", sessions._now_iso(), data={
            "previous_through_version": previous,
            "through_version": checkpoint.through_version,
            "before_tokens_estimate": before_tokens,
            "after_tokens_estimate": after_tokens,
            "trigger_tokens": trigger_tokens,
        })
        if sequence is None:
            return False
        conn.execute("INSERT INTO agent_context_checkpoints VALUES (?, ?, ?, ?)",
                     (sequence, session_id, checkpoint.through_version, checkpoint.summary))
        if stopped():
            conn.rollback()
            return False
        return True


def snapshot_idle(session_id: str, *, limit: int) -> tuple[Checkpoint, list[dict]]:
    """Read completed messages after the latest checkpoint for manual /compact on an idle chat."""
    from personai.agent import sessions

    with sessions.read_snapshot(), sessions._connect() as conn:
        session = conn.execute(
            "SELECT kind, parent_session_id FROM agent_sessions WHERE id=?",
            (session_id,),
        ).fetchone()
        if session is None:
            raise ValueError("当前会话不存在。")
        if session["kind"] not in ("chat", "task") or session["parent_session_id"]:
            raise ValueError("/compact 仅支持普通对话或任务会话。")
        active = conn.execute(
            "SELECT 1 FROM agent_turns WHERE session_id=? AND status IN ('submitted', 'running', 'waiting', 'settling') LIMIT 1",
            (session_id,),
        ).fetchone()
        if active is not None:
            raise ValueError("当前会话正在回复中，请等本轮结束后再执行 /compact。")
        checkpoint = _latest(conn, session_id)
        origin_missing = checkpoint is None
        effective = checkpoint if checkpoint is not None else Checkpoint(0, "")
        records = conn.execute(
            """SELECT m.*, t.status AS turn_status FROM agent_messages m
               LEFT JOIN agent_turns t ON t.id=m.turn_id
               WHERE m.session_id=? AND m.version>? AND m.role IN ('user', 'assistant')
                 AND m.kind NOT IN ('error', 'interaction_response')
                 AND (t.status='completed' OR t.id IS NULL)
               ORDER BY m.version LIMIT ?""",
            (session_id, effective.through_version, limit + 1),
        ).fetchall()
        if len(records) > limit:
            raise ValueError("历史消息过多，无法一次性手动压缩。")
        rows = sessions._with_attachments([dict(row) for row in records])

    if origin_missing:
        with sessions._write_lock, sessions._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO agent_context_origins (session_id, through_version) VALUES (?, 0)",
                (session_id,),
            )
    return effective, rows


def commit_manual(
    session_id: str,
    previous: int,
    checkpoint: Checkpoint,
    *,
    before_tokens: int,
    after_tokens: int,
    stopped=lambda: False,
) -> bool:
    """Atomically record a manual /compact checkpoint via a silent maintenance turn."""
    from personai.agent import sessions, turn_journal

    if stopped() or checkpoint.through_version <= previous:
        return False
    now = sessions._now_iso()
    maintenance_turn_id = f"agent-turn-compact-{uuid.uuid4().hex[:12]}"
    with sessions._write_lock, sessions._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            "SELECT 1 FROM agent_turns WHERE session_id=? AND status IN ('submitted', 'running', 'waiting', 'settling') LIMIT 1",
            (session_id,),
        ).fetchone()
        if stopped() or active is not None:
            return False
        current = _latest(conn, session_id)
        if current is None:
            conn.execute(
                "INSERT OR IGNORE INTO agent_context_origins (session_id, through_version) VALUES (?, 0)",
                (session_id,),
            )
            current = Checkpoint(0, "")
        if current.through_version != previous:
            return False
        eligible = conn.execute(
            """SELECT 1 FROM agent_messages m
               JOIN agent_turns source ON source.id=m.turn_id AND source.session_id=m.session_id
               WHERE m.session_id=? AND m.role='assistant' AND m.version=? AND source.status='completed'""",
            (session_id, checkpoint.through_version),
        ).fetchone()
        if eligible is None or stopped():
            return False
        conn.execute(
            """INSERT INTO agent_turns (id, session_id, agent_id, client_submit_id, retry_of_turn_id, status, started_at, completed_at)
               VALUES (?, ?, 'compaction', '', '', 'completed', ?, ?)""",
            (maintenance_turn_id, session_id, now, now),
        )
        turn_journal.append(conn, maintenance_turn_id, "turn/start", now, data={"manualCompaction": True})
        sequence = turn_journal.append(
            conn,
            maintenance_turn_id,
            "context/compacted",
            now,
            data={
                "manual": True,
                "previous_through_version": previous,
                "through_version": checkpoint.through_version,
                "before_tokens_estimate": before_tokens,
                "after_tokens_estimate": after_tokens,
            },
        )
        if sequence is None:
            conn.rollback()
            return False
        conn.execute(
            "INSERT INTO agent_context_checkpoints VALUES (?, ?, ?, ?)",
            (sequence, session_id, checkpoint.through_version, checkpoint.summary),
        )
        turn_journal.append(conn, maintenance_turn_id, "turn/end", now, data={"status": "completed"})
        if stopped():
            conn.rollback()
            return False
        return True

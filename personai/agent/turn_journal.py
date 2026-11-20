"""Append-only lifecycle metadata in the existing Agent SQLite store.

The caller owns the transaction. Tool details live in the evidence store;
this log keeps their execution IDs and the order in which facts were recorded.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any


def append(
    conn: sqlite3.Connection,
    turn_id: str,
    event_type: str,
    created_at: str,
    *,
    step: int | None = None,
    execution_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> int | None:
    # Legacy turns have no start event. A settled turn cannot gain later events.
    cursor = conn.execute(
        """INSERT INTO agent_turn_events (turn_id, event_type, created_at, step, execution_id, data_json)
           SELECT ?, ?, ?, ?, ?, ?
           WHERE (? = 'turn/start' OR EXISTS (
               SELECT 1 FROM agent_turn_events WHERE turn_id = ? AND event_type = 'turn/start'
           )) AND NOT EXISTS (
               SELECT 1 FROM agent_turn_events WHERE turn_id = ? AND event_type = 'turn/end'
           )""",
        (turn_id, event_type, created_at, step, execution_id, json.dumps(data or {}, ensure_ascii=False),
         event_type, turn_id, turn_id),
    )
    return cursor.lastrowid if cursor.rowcount else None


def _latest_step(conn: sqlite3.Connection, turn_id: str) -> int | None:
    row = conn.execute(
        """SELECT step FROM agent_turn_events WHERE turn_id = ? AND event_type = 'step/start'
           ORDER BY sequence DESC LIMIT 1""",
        (turn_id,),
    ).fetchone()
    return row["step"] if row is not None else None


def start_step(conn: sqlite3.Connection, turn_id: str, created_at: str) -> None:
    append(conn, turn_id, "step/start", created_at, step=(_latest_step(conn, turn_id) or 0) + 1)


def record_tool(
    conn: sqlite3.Connection, row: sqlite3.Row, *, first: bool, terminal: bool,
    hooks: list[dict[str, str]] | None = None,
) -> None:
    turn_id, execution_id = row["turn_id"], row["id"]
    if first:
        step = _latest_step(conn, turn_id)
        append(conn, turn_id, "tool_call", row["created_at"], step=step, execution_id=execution_id,
               data={"name": row["tool_name"], "call_id": row["call_id"], **({"hooks": hooks} if hooks else {})})
    elif terminal:
        call = conn.execute(
            """SELECT step FROM agent_turn_events
               WHERE turn_id = ? AND execution_id = ? AND event_type = 'tool_call'""",
            (turn_id, execution_id),
        ).fetchone()
        if call is None:
            return
        step = call["step"]
    else:
        return
    if terminal:
        executed = row["executed"]
        append(conn, turn_id, "tool_result", row["completed_at"], step=step, execution_id=execution_id,
               data={"status": row["status"], "executed": None if executed is None else bool(executed),
                     "duration_ms": row["duration_ms"]})


def read(conn: sqlite3.Connection, turn_id: str, *, after: int = 0, limit: int = 100) -> list[dict]:
    rows = conn.execute(
        """SELECT sequence, turn_id, event_type, created_at, step, execution_id, data_json
           FROM agent_turn_events WHERE turn_id = ? AND sequence > ? ORDER BY sequence LIMIT ?""",
        (turn_id, max(0, int(after)), max(1, min(int(limit), 200))),
    )
    events = []
    for row in rows:
        event = dict(row)
        event["data"] = json.loads(event.pop("data_json"))
        events.append(event)
    return events

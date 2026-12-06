"""Append-only lifecycle metadata in the existing Agent SQLite store.

The caller owns the transaction. Tool details live in the evidence store;
this log keeps their execution IDs and the order in which facts were recorded.
"""
from __future__ import annotations

import json
import re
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


def record_execution(conn: sqlite3.Connection, turn_id: str, event: dict, now: str) -> dict | None:
    kind = event.get('event')
    if kind == 'first_output':
        duration = event.get('duration_ms')
        if type(duration) is not int or duration < 0:
            return None
        existing = conn.execute(
            "SELECT 1 FROM agent_turn_events WHERE turn_id = ? AND event_type = 'output/first'", (turn_id,),
        ).fetchone()
        if existing:
            return None
        return _record_event(conn, turn_id, 'output/first', now, _latest_step(conn, turn_id),
                             {'duration_ms': duration})

    phase, span_id = event.get('phase'), event.get('span_id')
    if (phase not in ('context', 'model', 'approval', 'question', 'tools')
            or not isinstance(span_id, str) or re.fullmatch(r'[a-f0-9]{32}', span_id) is None
            or kind not in ('start', 'end')):
        return None
    rows = conn.execute(
        """SELECT event_type, step, data_json FROM agent_turn_events
           WHERE turn_id = ? AND event_type IN ('phase/start', 'phase/end')
             AND json_extract(data_json, '$.span_id') = ? ORDER BY sequence""",
        (turn_id, span_id),
    ).fetchall()
    data = {'phase': phase, 'span_id': span_id}
    step = _latest_step(conn, turn_id)
    if kind == 'start':
        if rows:
            return None
        for field in ('count', 'attempt'):
            value = event.get(field)
            if type(value) is int and 1 <= value <= 1000:
                data[field] = value
        if type(event.get('parallel')) is bool:
            data['parallel'] = event['parallel']
    else:
        if len(rows) != 1 or rows[0]['event_type'] != 'phase/start':
            return None
        data = json.loads(rows[0]['data_json'])
        if data['phase'] != phase:
            return None
        status, duration = event.get('status'), event.get('duration_ms')
        if (status not in ('completed', 'failed', 'cancelled', 'rejected', 'timed_out')
                or type(duration) is not int or duration < 0):
            return None
        data.update(status=status, duration_ms=duration)
        step = rows[0]['step']
    return _record_event(conn, turn_id, 'phase/' + kind, now, step, data)


def _record_event(conn, turn_id, event_type, now, step, data) -> dict | None:
    sequence = append(conn, turn_id, event_type, now, step=step, data=data)
    if sequence is None:
        return None
    return {'sequence': sequence, 'turn_id': turn_id, 'event_type': event_type,
            'created_at': now, 'step': step, 'execution_id': None, 'data': data}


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

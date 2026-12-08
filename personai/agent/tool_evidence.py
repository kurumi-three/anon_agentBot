"""Bounded, redacted evidence for actual tool attempts, not model reasoning."""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from itertools import islice
from typing import Any

from personai.agent import sessions as agent_sessions, turn_journal
from personai.common import event_bus
from personai.common.redaction import redact_text
from personai.tools.hooks import sanitize_hook_records

_ACTIVE = {"pending", "waiting", "running"}
_TERMINAL = {"completed", "failed", "rejected", "skipped", "cancelled", "interrupted"}
_KEYS = re.compile(r"(?i)(apikey|token|password|passwd|secret|authorization|cookie|privatekey|credential)")
_PAYLOAD = {"content", "body", "text", "prompt", "data", "base64", "bytes", "image", "filecontent", "html"}


def sanitize_arguments(value: Any, *, secrets: tuple[str, ...] = (), depth: int = 0) -> Any:
    if depth > 4:
        return "[OMITTED DEPTH]"
    if isinstance(value, dict):
        out = {}
        for key, item in islice(value.items(), 20):
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            name = redact_text(key, secrets=secrets, limit=100)
            out[name] = ("[REDACTED]" if _KEYS.search(normalized) else
                         "[OMITTED PAYLOAD]" if normalized in _PAYLOAD else
                         sanitize_arguments(item, secrets=secrets, depth=depth + 1))
        if len(value) > 20:
            out["_truncated"] = True
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_arguments(v, secrets=secrets, depth=depth + 1) for v in value[:20]]
    if isinstance(value, bytes):
        return "[OMITTED BYTES]"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return redact_text(value, secrets=secrets, limit=500)


def _argument_secrets(value: Any, depth: int = 0) -> tuple[str, ...]:
    """Also redact unlabelled result echoes of credentials passed to this tool."""
    if depth > 4:
        return ()
    found = []
    if isinstance(value, dict):
        for key, item in islice(value.items(), 20):
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if _KEYS.search(normalized) and isinstance(item, str) and item:
                found.append(item)
            else:
                found.extend(_argument_secrets(item, depth + 1))
    elif isinstance(value, (list, tuple)):
        for item in value[:20]:
            found.extend(_argument_secrets(item, depth + 1))
    return tuple(found)


def sanitize_event(event: dict, *, secrets: tuple[str, ...] = ()) -> dict:
    from personai.agent.artifacts import normalize_outputs
    secrets = secrets + _argument_secrets(event.get("arguments"))
    args = sanitize_arguments(event.get("arguments", {}), secrets=secrets)
    if len(json.dumps(args, ensure_ascii=False)) > 6000:
        args = {"_summary": "[OMITTED LARGE ARGUMENTS]"}
    duration = event.get("durationMs")
    return {
        "executionId": str(event.get("executionId") or "")[:100],
        "callId": redact_text(event.get("callId"), secrets=secrets, limit=160),
        "name": redact_text(event.get("name"), secrets=secrets, limit=120),
        "round": max(0, int(event.get("round") or 0)),
        "status": str(event.get("status") or ""),
        "arguments": args,
        "resultSummary": redact_text(event.get("resultSummary"), secrets=secrets),
        "error": redact_text(event.get("error"), secrets=secrets, limit=1000),
        "durationMs": max(0, int(duration)) if isinstance(duration, (int, float)) and math.isfinite(duration) else None,
        "executed": event.get("executed") if isinstance(event.get("executed"), bool) else None,
        "artifacts": normalize_outputs(event.get("artifacts"), secrets=secrets),
        **({"hookDecisions": hooks} if (hooks := sanitize_hook_records(event.get("hookDecisions"))) else {}),
    }


def _item(row) -> dict:
    item = dict(row)
    item["arguments"] = json.loads(item.pop("arguments_json"))
    item["executed"] = None if item["executed"] is None else bool(item["executed"])
    return item


def record(session_id: str, turn_id: str, event: dict, *, command_output: str = "") -> dict:
    data = sanitize_event(event)
    status = data["status"]
    if status not in _ACTIVE | _TERMINAL or not data["executionId"]:
        raise ValueError("Invalid tool evidence event")
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    with agent_sessions._write_lock, agent_sessions._connect() as conn:
        turn = conn.execute("SELECT session_id FROM agent_turns WHERE id=?", (turn_id,)).fetchone()
        if turn is None or turn["session_id"] != session_id:
            raise ValueError("Tool evidence turn does not belong to session")
        existing = conn.execute("SELECT * FROM agent_tool_executions WHERE id=?", (data["executionId"],)).fetchone()
        if existing:
            if existing["session_id"] != session_id or existing["turn_id"] != turn_id:
                raise ValueError("Tool evidence identity belongs to another turn")
            if existing["status"] in _TERMINAL:
                return _item(existing)
            order = {"pending": 0, "waiting": 1, "running": 2}
            if status in order and order[status] < order[existing["status"]]:
                return _item(existing)
        conn.execute("""
            INSERT INTO agent_tool_executions
                (id, session_id, turn_id, call_id, tool_name, round_number, status,
                 arguments_json, result_summary, error, executed, duration_ms, created_at, updated_at, completed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET status=excluded.status,
                result_summary=excluded.result_summary, error=excluded.error,
                executed=excluded.executed, duration_ms=excluded.duration_ms,
                updated_at=excluded.updated_at, completed_at=excluded.completed_at
        """, (data["executionId"], session_id, turn_id, data["callId"], data["name"],
              data["round"], status, json.dumps(data["arguments"], ensure_ascii=False),
              data["resultSummary"], data["error"], data["executed"], data["durationMs"],
              now, now, now if status in _TERMINAL else None))
        fingerprint = event.get('_callFingerprint')
        if isinstance(fingerprint, str) and re.fullmatch('[a-f0-9]{64}', fingerprint):
            conn.execute("INSERT OR IGNORE INTO agent_tool_fingerprints VALUES (?, ?)",
                         (data['executionId'], fingerprint))
        row = conn.execute("SELECT * FROM agent_tool_executions WHERE id=?", (data["executionId"],)).fetchone()
        if command_output and status in {"completed", "failed"} and data["executed"] and data["name"] != "read_command_output":
            conn.execute("INSERT OR IGNORE INTO agent_command_outputs(execution_id, output) VALUES (?, ?)",
                         (row["id"], command_output))
        turn_journal.record_tool(conn, row, first=existing is None, terminal=status in _TERMINAL,
                                 hooks=data.get("hookDecisions"))
        from personai.agent.artifacts import record_outputs
        outputs = record_outputs(conn, _item(row), data['artifacts'])
    result = _item(row)
    event_bus.publish("agent.tool.updated", {"sessionId": session_id, "turnId": turn_id, "execution": result}, source="tool_evidence")
    for artifact in outputs:
        event_bus.publish('agent.artifact.updated', {'sessionId': session_id, 'artifact': artifact}, source='tool_evidence')
    return result


@agent_sessions.read_snapshot()
def page(session_id: str, *, before: int = 0, limit: int = 100) -> dict:
    size = max(1, min(int(limit), 200))
    with agent_sessions._connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM agent_tool_executions WHERE session_id=?", (session_id,)).fetchone()[0]
        rows = conn.execute("""SELECT * FROM agent_tool_executions WHERE session_id=?
            AND (? <= 0 OR sequence < ?) ORDER BY sequence DESC LIMIT ?""",
            (session_id, before, before, size + 1)).fetchall()
    items = [_item(row) for row in reversed(rows[:size])]
    return {"sessionId": session_id, "items": items, "total": total,
            "hasMore": len(rows) > size, "nextBefore": items[0]["sequence"] if items else 0}


def execution(session_id: str, execution_id: str):
    with agent_sessions._connect() as conn:
        row = conn.execute('SELECT * FROM agent_tool_executions WHERE session_id=? AND id=?',
                           (session_id, execution_id)).fetchone()
    return _item(row) if row else None


def settle(session_id: str, *, turn_id: str = "", reason: str = "interrupted") -> None:
    with agent_sessions._connect() as conn:
        rows = conn.execute("""SELECT * FROM agent_tool_executions WHERE session_id=?
            AND (?='' OR turn_id=?) AND status IN ('pending','waiting','running')""",
            (session_id, turn_id, turn_id)).fetchall()
    for row in rows:
        # Cancellation cannot establish an in-flight handler's external effects.
        uncertain = row["status"] == "running"
        record(session_id, row["turn_id"], {
            "executionId": row["id"], "status": "interrupted" if uncertain else "cancelled",
            "executed": None if uncertain else False,
            "error": ("运行已结束，工具结果未确认；可能已经产生操作，请核实后再重试。"
                      if uncertain else "调用未执行，运行已结束：" + reason),
        })


def record_thought(
    session_id: str, turn_id: str, round_number: int, content: str, *, secrets: tuple[str, ...] = (),
) -> dict | None:
    safe = redact_text(content, secrets=secrets, limit=12000, preserve_lines=True).strip()
    if not safe or not session_id or not turn_id:
        return None
    round_no = max(0, int(round_number or 0))
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    with agent_sessions._write_lock, agent_sessions._connect() as conn:
        turn = conn.execute("SELECT session_id FROM agent_turns WHERE id=?", (turn_id,)).fetchone()
        if turn is None or turn["session_id"] != session_id:
            return None
        conn.execute(
            """INSERT INTO agent_turn_thoughts (turn_id, session_id, round_number, content, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(turn_id, round_number) DO UPDATE SET
                   content=excluded.content, updated_at=excluded.updated_at""",
            (turn_id, session_id, round_no, safe, now, now),
        )
        row = conn.execute(
            "SELECT * FROM agent_turn_thoughts WHERE turn_id=? AND round_number=?",
            (turn_id, round_no),
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    event_bus.publish(
        "agent.thought.updated",
        {"sessionId": session_id, "turnId": turn_id, "thought": item},
        source="tool_evidence",
    )
    return item


@agent_sessions.read_snapshot()
def thoughts_for_session(session_id: str, *, limit: int = 300) -> list[dict]:
    size = max(1, min(int(limit), 500))
    with agent_sessions._connect() as conn:
        rows = conn.execute(
            """SELECT * FROM agent_turn_thoughts WHERE session_id=?
               ORDER BY created_at DESC, round_number DESC LIMIT ?""",
            (session_id, size),
        ).fetchall()
    return [dict(row) for row in reversed(rows)]


def record_widget(
    session_id: str,
    turn_id: str,
    *,
    widget_id: str,
    round_number: int = 0,
    title: str,
    html: str,
    secrets: tuple[str, ...] = (),
) -> dict | None:
    safe_title = redact_text(title, secrets=secrets, limit=80).strip() or "可视化卡片"
    safe_html = redact_text(html, secrets=secrets, limit=60000, preserve_lines=True).strip()
    if not safe_html or not session_id or not turn_id or not widget_id:
        return None
    round_no = max(0, int(round_number or 0))
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    with agent_sessions._write_lock, agent_sessions._connect() as conn:
        turn = conn.execute("SELECT session_id FROM agent_turns WHERE id=?", (turn_id,)).fetchone()
        if turn is None or turn["session_id"] != session_id:
            return None
        conn.execute(
            """INSERT INTO agent_turn_widgets (id, session_id, turn_id, round_number, title, html, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET title=excluded.title, html=excluded.html""",
            (str(widget_id)[:100], session_id, turn_id, round_no, safe_title, safe_html, now),
        )
        row = conn.execute("SELECT * FROM agent_turn_widgets WHERE id=?", (str(widget_id)[:100],)).fetchone()
    if row is None:
        return None
    item = dict(row)
    event_bus.publish(
        "agent.widget.updated",
        {"sessionId": session_id, "turnId": turn_id, "widget": item},
        source="tool_evidence",
    )
    return item


@agent_sessions.read_snapshot()
def widgets_for_session(session_id: str, *, limit: int = 100) -> list[dict]:
    size = max(1, min(int(limit), 200))
    with agent_sessions._connect() as conn:
        rows = conn.execute(
            """SELECT * FROM agent_turn_widgets WHERE session_id=?
               ORDER BY created_at DESC, rowid DESC LIMIT ?""",
            (session_id, size),
        ).fetchall()
    return [dict(row) for row in reversed(rows)]

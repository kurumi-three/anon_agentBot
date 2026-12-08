"""Content-free timing reports from durable execution events and tool receipts."""
from __future__ import annotations

from datetime import datetime, timezone

from personai.agent import sessions

PHASES = ('context', 'model', 'tools', 'approval', 'question')


def _milliseconds(start, end):
    if not start or not end:
        return None
    try:
        return max(0, round((datetime.fromisoformat(end.replace('Z', '+00:00'))
                             - datetime.fromisoformat(start.replace('Z', '+00:00'))).total_seconds() * 1000))
    except (TypeError, ValueError):
        return None


@sessions.read_snapshot()
def turn_diagnostics(session_id: str, turn_id: str) -> dict | None:
    turn = sessions.get_turn(turn_id)
    if not turn or turn['session_id'] != session_id:
        return None
    now = datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    phases = {name: dict(durationMs=0, completed=0, unfinished=0) for name in PHASES}
    with sessions._connect() as conn:
        counters = conn.execute(
            """SELECT SUM(event_type='step/start') AS steps,
                      MAX(CASE WHEN event_type='output/first' THEN json_extract(data_json, '$.duration_ms') END) AS first_output
               FROM agent_turn_events WHERE turn_id=?""", (turn_id,)).fetchone()
        model_steps = counters['steps'] or 0
        first_output = counters['first_output']
        rows = conn.execute(
            """SELECT json_extract(data_json, '$.phase') AS phase,
                      SUM(CASE WHEN event_type='phase/end' THEN json_extract(data_json, '$.duration_ms') ELSE 0 END) AS duration,
                      SUM(event_type='phase/start') AS started, SUM(event_type='phase/end') AS completed
               FROM agent_turn_events WHERE turn_id=? AND event_type IN ('phase/start', 'phase/end')
               GROUP BY json_extract(data_json, '$.phase')""", (turn_id,))
        for row in rows:
            if row['phase'] in phases:
                phases[row['phase']] = dict(durationMs=row['duration'], completed=row['completed'],
                                             unfinished=max(0, row['started'] - row['completed']))
        tools = [dict(row) for row in conn.execute(
            """SELECT tool_name AS name, status, COUNT(*) AS calls,
                      SUM(COALESCE(duration_ms, 0)) AS durationMs,
                      SUM(duration_ms IS NULL) AS unknownDurations
               FROM agent_tool_executions WHERE session_id=? AND turn_id=?
               GROUP BY tool_name, status ORDER BY MIN(sequence)""", (session_id, turn_id))]
    # Incomplete spans have no monotonic duration after process loss.
    return dict(schemaVersion=1, sessionId=session_id, turnId=turn_id,
                status=turn['status'], collectedAt=now,
                startedAt=turn.get('started_at'), completedAt=turn.get('completed_at'),
                durationMs=_milliseconds(turn.get('started_at'), turn.get('completed_at') or now),
                firstOutputMs=first_output, modelSteps=model_steps,
                hasTiming=any(p['completed'] or p['unfinished'] for p in phases.values()),
                phases=phases, tools=tools,
                timingSemantics='Phase durations may overlap. Tools include approval/question waits; '
                                'per-tool durations include concurrent calls. Do not sum them as wall time.')

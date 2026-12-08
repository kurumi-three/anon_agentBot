"""Conservative duration ranges for repeated, unchanged single-turn tasks."""
from __future__ import annotations

import json
import math

from personai.agent import sessions
from personai.agent.diagnostics import _milliseconds


def session_estimate(session: dict, turns: list[dict], spec: dict | None,
                     participants: list[dict]) -> dict | None:
    # A continuation or a changed objective has a different amount of work.
    if (session['status'] != 'running' or not session.get('workspace_id')
            or not spec or spec.get('strategy') != 'single'
            or not spec.get('objective') or len(turns) != 1):
        return None
    turn = turns[0]
    if turn['status'] != 'running' or turn.get('retry_of_turn_id'):
        return None
    with sessions._connect() as conn:
        actual_turns = conn.execute('SELECT id FROM agent_turns WHERE session_id=? LIMIT 2',
                                    (session['id'],)).fetchall()
        if len(actual_turns) != 1:
            return None
        if not _uninterrupted(conn, session['id'], turn['id']):
            return None
        # Fix the cohort at turn start so concurrent completions cannot move its range.
        candidates = conn.execute(
            """SELECT s.id, s.reasoning_effort, h.spec_json FROM (
                 SELECT * FROM agent_sessions WHERE workspace_id=? AND created_at<=?
                 ORDER BY created_at DESC LIMIT 40
               ) s JOIN agent_harness_specs h ON h.session_id=s.id
               WHERE s.id<>? AND s.status='completed' AND s.runtime_kind=?
                 AND s.completed_at<=? ORDER BY s.created_at DESC""",
            (session['workspace_id'], session['created_at'], session['id'],
             session['runtime_kind'], turn['started_at']),
        ).fetchall()
        identities = {(p['id'], p['providerId']) for p in participants}
        samples = []
        for candidate in candidates:
            if (candidate['reasoning_effort'] != session.get('reasoning_effort', 'default')
                    or json.loads(candidate['spec_json']) != spec):
                continue
            previous_participants = conn.execute(
                'SELECT agent_id, provider_id FROM agent_session_participants WHERE session_id=?',
                (candidate['id'],),
            ).fetchall()
            if {(p['agent_id'], p['provider_id']) for p in previous_participants} != identities:
                continue
            previous = conn.execute('SELECT * FROM agent_turns WHERE session_id=? LIMIT 2',
                                    (candidate['id'],)).fetchall()
            if len(previous) != 1:
                continue
            old = previous[0]
            if (old['status'] != 'completed' or old['retry_of_turn_id']
                    or not _uninterrupted(conn, candidate['id'], old['id'])):
                continue
            # Older records without timing cannot establish whether a wait occurred.
            timed = conn.execute(
                """SELECT 1 FROM agent_turn_events WHERE turn_id=? AND event_type='phase/end'
                   AND json_extract(data_json, '$.phase')='model' LIMIT 1""", (old['id'],),
            ).fetchone()
            duration = _milliseconds(old['started_at'], old['completed_at'])
            if timed and duration and duration > 0:
                samples.append(duration)
            if len(samples) == 20:
                break
    if len(samples) < 5:
        return None
    samples.sort()
    return dict(turnId=turn['id'], sampleCount=len(samples),
                lowerMs=samples[math.floor((len(samples) - 1) * .2)],
                upperMs=samples[math.ceil((len(samples) - 1) * .8)])


def _uninterrupted(conn, session_id: str, turn_id: str) -> bool:
    # Exclude human waiting, changed requirements and tool failures from the cohort.
    changed = conn.execute(
        'SELECT 1 FROM agent_session_commands WHERE session_id=? LIMIT 1', (session_id,),
    ).fetchone()
    waited = conn.execute(
        """SELECT 1 FROM agent_turn_events WHERE turn_id=? AND event_type='phase/start'
           AND json_extract(data_json, '$.phase') IN ('approval', 'question') LIMIT 1""",
        (turn_id,),
    ).fetchone()
    failed = conn.execute(
        """SELECT 1 FROM agent_tool_executions WHERE turn_id=?
           AND status IN ('failed', 'rejected', 'cancelled', 'interrupted', 'waiting') LIMIT 1""",
        (turn_id,),
    ).fetchone()
    return not (changed or waited or failed)

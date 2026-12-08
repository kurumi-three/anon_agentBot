"""Durable, sequential continuation of interrupted local workbench tasks."""
from __future__ import annotations

import threading
import json
import os
from pathlib import Path

from personai.agent import sessions
from personai.common.log import get_logger

_log = get_logger('startup-continuation')
READ_TOOLS = frozenset({'read_file', 'list_files', 'search_workspace', 'web_search', 'web_fetch',
                        'recall_memory', 'read_command_output', 'job_list', 'job_output'})
FILE_WRITES = frozenset({'write_file', 'edit_file', 'save_document', 'import_study_material'})


def enqueue(session: dict, turn_id: str) -> None:
    spec = sessions.get_harness_spec(session['id']) or {}
    desktop = session.get('kind') == 'chat' and (spec.get('conversation') or {}).get('channel') == 'desktop'
    manual = session.get('kind') == 'task' and spec.get('taskOrigin') == 'manual'
    if (session.get('parent_session_id') or session.get('runtime_kind') != 'chat_api'
            or session.get('status') != 'running' or not (desktop or manual)):
        return
    # A user decision remains a user decision across restarts.
    with sessions._connect() as conn:
        waiting = conn.execute(
            """SELECT 1 FROM agent_turn_events s WHERE s.turn_id=? AND s.event_type='phase/start'
               AND json_extract(s.data_json, '$.phase') IN ('approval', 'question')
               AND NOT EXISTS (SELECT 1 FROM agent_turn_events e WHERE e.turn_id=s.turn_id
                 AND e.event_type='phase/end' AND json_extract(e.data_json, '$.span_id')=
                     json_extract(s.data_json, '$.span_id')) LIMIT 1""", (turn_id,)).fetchone()
    if waiting:
        return
    with sessions._write_lock, sessions._connect() as conn:
        conn.execute("""INSERT INTO agent_startup_continuations(session_id, source_turn_id) VALUES (?, ?)
                        ON CONFLICT(session_id) DO UPDATE SET source_turn_id=excluded.source_turn_id,
                            state='pending', reason=''
                        WHERE agent_startup_continuations.source_turn_id != excluded.source_turn_id""",
                     (session['id'], turn_id))


def cancel_pending(session_id: str) -> bool:
    with sessions._write_lock, sessions._connect() as conn:
        result = conn.execute("UPDATE agent_startup_continuations SET state='cancelled' WHERE session_id=? AND state='pending'",
                              (session_id,))
        return result.rowcount > 0


def _state(session_id, state, reason=''):
    with sessions._write_lock, sessions._connect() as conn:
        conn.execute('UPDATE agent_startup_continuations SET state=?, reason=? WHERE session_id=?',
                     (state, reason, session_id))


def eligibility(session_id: str, source_turn_id: str) -> str:
    from personai.agent.file_permissions import ensure
    from personai.agent.recovery import verify_artifacts
    try:
        policy = ensure(session_id)
    except (ValueError, OSError):
        return '工作区或权限已变化，请检查后继续'
    chain, current, attempts = [], source_turn_id, 0
    while current and current not in chain and len(chain) < 50:
        turn = sessions.get_turn(current) or {}
        if turn.get('session_id') != session_id:
            return '恢复来源不完整，请手动继续'
        chain.append(current)
        attempts += str(turn.get('client_submit_id') or '').startswith('startup-continuation:')
        current = turn.get('retry_of_turn_id')
    if current or attempts >= 3:
        return '连续重启接续已达到上限，请检查后继续'
    session = sessions.get_session(session_id) or {}
    if session.get('kind') == 'task' and session.get('workspace_id'):
        from personai.workspace import task_service
        from personai.agent import planning
        task = task_service.get_task(session['workspace_id'])
        saved = sessions.get_harness_spec(session_id) or {}
        plan = (task or {}).get('planReview')
        approved = saved.get('approvedPlan') or {}
        if task is None or task.get('status') in ('done', 'cancelled'):
            return '原委托已删除或结束，请检查后继续'
        if plan and (plan.get('status') != 'executing'
                     or plan.get('fingerprint') != planning.fingerprint(task)
                     or plan.get('revision') != approved.get('revision')):
            return '委托计划已变化，请重新确认'
    checks = verify_artifacts(session_id, chain)
    if any(item['status'] != 'matches' for item in checks):
        return '已有产物已变化或无法核对，请检查后继续'
    checked_executions = {item['executionId'] for item in checks}
    checked_paths = {os.path.normcase(os.path.normpath(str(Path(policy['root']) / item['path'])))
                     for item in checks}
    marks = ','.join('?' for _ in chain)
    with sessions._connect() as conn:
        rows = conn.execute(
            f"""SELECT e.*, f.fingerprint FROM agent_tool_executions e
                LEFT JOIN agent_tool_fingerprints f ON f.execution_id=e.id
                WHERE e.session_id=? AND e.turn_id IN ({marks})""", (session_id, *chain)).fetchall()
        jobs = conn.execute(f"SELECT status FROM agent_command_jobs WHERE session_id=? AND turn_id IN ({marks})",
                            (session_id, *chain)).fetchall()
    if any(row['status'] != 'completed' for row in jobs):
        return '后台命令的结果需要核对，请手动继续'
    for row in rows:
        if row['executed'] == 0 or row['tool_name'] in READ_TOOLS:
            continue
        if row['tool_name'] == 'run_command' and row['status'] == 'completed' and row['executed'] == 1 and row['fingerprint']:
            continue
        if row['tool_name'] in FILE_WRITES and row['status'] == 'completed' and row['executed'] == 1 and row['fingerprint']:
            if row['id'] in checked_executions:
                continue
            # The artifact store retains the latest receipt for a path. Earlier
            # edits in this retry chain are covered by that verified final file.
            path = json.loads(row['arguments_json']).get('path')
            if row['tool_name'] in ('write_file', 'edit_file') and isinstance(path, str):
                absolute = os.path.normcase(os.path.normpath(str(Path(policy['root']) / path)))
                if absolute in checked_paths:
                    continue
        return '存在进程、外部操作或缺少核对回执的写入，请核实结果后继续'
    return ''


class StartupContinuation:
    def __init__(self, host):
        self.host = host
        self._stop = threading.Event()
        self._thread = None
        self._active: tuple[str, str] | None = None

    def task_sessions(self) -> dict[str, str]:
        with sessions._connect() as conn:
            rows = conn.execute(
                """SELECT s.workspace_id, s.id FROM agent_startup_continuations c
                   JOIN agent_sessions s ON s.id=c.session_id
                   WHERE s.kind='task' AND (c.state='pending' OR
                     (c.state='started' AND s.status IN ('running','pausing','paused')))""")
            return {row['workspace_id']: row['id'] for row in rows}

    def stop_task(self, task_id: str) -> bool:
        sid = self.task_sessions().get(task_id)
        return bool(sid and self.host.cancel_session(sid).get('ok'))

    def start(self):
        with self.host._submit_lock:
            if self._stop.is_set() or self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run, name='startup-continuation', daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        with self.host._submit_lock:
            active = self._active
        if active:
            self.host.cancel_session(active[0])
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)

    def _run(self):
        with sessions._connect() as conn:
            pending = [dict(row) for row in conn.execute(
                "SELECT * FROM agent_startup_continuations WHERE state='pending' ORDER BY rowid")]
        for item in pending:
            if self._stop.is_set():
                return
            sid, tid = item['session_id'], item['source_turn_id']
            try:
                reason = eligibility(sid, tid)
                with self.host._submit_lock:
                    if self._stop.is_set():
                        return
                    with sessions._connect() as conn:
                        queued = conn.execute('SELECT state FROM agent_startup_continuations WHERE session_id=?', (sid,)).fetchone()
                    latest = sessions.latest_turn(sid) or {}
                    if not queued or queued['state'] != 'pending':
                        continue
                    if latest.get('id') != tid or latest.get('status') != 'interrupted' or self.host.has_runtime(sid):
                        _state(sid, 'superseded')
                        continue
                    if reason:
                        _state(sid, 'needs_review', reason)
                        sessions.append_message(sid, role='system', kind='lifecycle', status='interrupted',
                                                content='启动恢复需要核对。' + reason)
                        continue
                    # retry_turn performs current scope checks and creates the new
                    # attempt idempotently. Pending survives a crash before submission.
                    result = self.host.retry_turn(sid, turn_id=tid, client_submit_id='startup-continuation:' + tid)
                    self._active = (sid, result['turnId'])
                    _state(sid, 'started')
                while not self._stop.wait(0.2) and (self.host.has_runtime(sid) or sid in self.host._goal_turns):
                    pass
                if self._stop.is_set():
                    return
                session = sessions.get_session(sid) or {}
                task_id = session.get('workspace_id') if session.get('kind') == 'task' else ''
                if task_id:
                    from personai.workspace import task_service
                    turn = sessions.latest_turn(sid) or {}
                    if turn.get('status') == 'completed':
                        messages = sessions.list_turn_messages(turn['id'])
                        answer = next((m['content'] for m in reversed(messages) if m['role'] == 'assistant'), '')
                        task_service.complete_task(task_id, answer, source='startup-continuation')
                    elif turn.get('status') in ('failed', 'cancelled', 'interrupted'):
                        task_service.stop_task(task_id, source='startup-continuation')
                with self.host._submit_lock:
                    self._active = None
            except Exception:
                _log.exception('启动接续失败，会话保留供手动继续')
                _state(sid, 'needs_review', '接续启动失败，请手动继续')
                with self.host._submit_lock:
                    self._active = None

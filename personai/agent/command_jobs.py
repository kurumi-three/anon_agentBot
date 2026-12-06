"""Host-owned PowerShell jobs. SQLite retains receipts while the Host owns live workers."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, RLock, Thread
import time
from uuid import uuid4

from personai.agent import sessions, tool_context
from personai.common import event_bus
from personai.common.log import get_logger
from personai.common.redaction import redact_text
from personai.tools.capabilities import ToolCapabilities
from personai.tools.types import ToolResult, ToolSpec

_log = get_logger("command_jobs")


@dataclass
class _Job:
    session: str
    turn: str
    id: str = field(default_factory=lambda: "job-" + uuid4().hex)
    stop: Event = field(default_factory=Event)
    done: Event = field(default_factory=Event)
    preview: str = ""
    detached: bool = False
    result: ToolResult | None = None


def _publish(job: _Job, status: str, output: str):
    item = {"id": job.id, "turnId": job.turn, "status": status, "output": output[-4000:]}
    event_bus.publish("agent.job.updated", {"sessionId": job.session, "turnId": job.turn, "job": item},
                      source="command_jobs")


class CommandJobs:
    def __init__(self):
        self._lock = RLock()
        self._live: dict[str, _Job] = {}
        self._closed = False

    def run(self, launch, *, cwd: Path, wait: int, should_stop, secrets: tuple[str, ...], foreground_output):
        session, turn = tool_context.current()
        job = _Job(session, turn)
        with self._lock:
            if self._closed or should_stop():
                return ToolResult(False, "", "命令启动已取消。")
            if sum(item.session == session for item in self._live.values()) >= 4:
                return ToolResult(False, "", "本会话已有 4 个运行中的命令作业。请先查询或等待已有作业。")
            with sessions._write_lock, sessions._connect() as conn:
                conn.execute("INSERT INTO agent_command_jobs(id, session_id, turn_id, cwd, status) "
                             "VALUES (?, ?, ?, ?, 'foreground')", (job.id, session, turn, str(cwd)))
            self._live[job.id] = job
            try:
                Thread(target=self._execute, args=(job, launch, should_stop, secrets, foreground_output),
                       name=job.id, daemon=True).start()
            except Exception:
                self._live.pop(job.id)
                with sessions._write_lock, sessions._connect() as conn:
                    conn.execute("DELETE FROM agent_command_jobs WHERE id=?", (job.id,))
                raise
        job.done.wait(wait)
        with self._lock:
            if job.result is not None:
                return job.result
            try:
                with sessions._write_lock, sessions._connect() as conn:
                    conn.execute("UPDATE agent_command_jobs SET status='running' WHERE id=?", (job.id,))
            except Exception:
                job.stop.set()
                raise
            job.detached = True
            preview = job.preview
        _publish(job, "running", preview)
        return ToolResult(True, f"命令仍在运行，作业 ID {job.id}。可继续其他工作，汇报命令结果前用 job_output 确认终态。")

    def _execute(self, job, launch, should_stop, secrets, foreground_output):
        def stopped():
            return job.stop.is_set() or should_stop()

        def preview(text):
            safe = redact_text(text, secrets=secrets, limit=None, preserve_lines=True)
            with self._lock:
                job.preview = safe[-4000:]
                foreground = not job.detached
            if not foreground:
                _publish(job, "running", safe)
            elif foreground_output:
                foreground_output(safe)

        try:
            if stopped():
                status, result = "cancelled", ToolResult(False, "", "作业已取消。")
            else:
                status, result = launch(stopped, preview)
        except Exception as exc:
            status, result = "failed", ToolResult(False, "", f"命令执行失败：{exc}")
        output = redact_text(result.error or result.content, secrets=secrets, limit=34000, preserve_lines=True)
        safe_result = ToolResult(result.ok, output, "" if result.ok else output)
        with self._lock:
            try:
                with sessions._write_lock, sessions._connect() as conn:
                    if job.detached:
                        conn.execute("UPDATE agent_command_jobs SET status=?, output=? WHERE id=?",
                                     (status, output, job.id))
                    else:
                        conn.execute("DELETE FROM agent_command_jobs WHERE id=?", (job.id,))
            except Exception:
                _log.exception("命令作业结果保存失败 %s", job.id)
                safe_result = ToolResult(False, "", "作业已经结束，结果保存失败。")
                status = "failed"
            job.result = safe_result
            detached = job.detached
        try:
            if detached:
                _publish(job, status, output)
                sessions.append_message(job.session, role="system", kind="lifecycle", turn_id=job.turn,
                                        content=f"后台命令 {job.id} 已结束（{status}）。可用 job_output 查询输出。")
        except Exception:
            _log.exception("未能发布命令作业的结束通知 %s", job.id)
        finally:
            with self._lock:
                self._live.pop(job.id, None)
                job.done.set()

    def cancel(self, session: str, turn: str = "") -> int:
        with self._lock:
            jobs = [job for job in self._live.values() if job.session == session and (not turn or job.turn == turn)]
            for job in jobs:
                job.stop.set()
        return len(jobs)

    def shutdown(self):
        with self._lock:
            self._closed = True
            jobs = list(self._live.values())
            for job in jobs:
                job.stop.set()
        for job in jobs:
            job.done.wait()

    def recover(self):
        # Desktop startup holds the data-directory lock. An old Job Object was
        # closed by Windows on process exit. Never run a saved command again.
        with self._lock, sessions._write_lock, sessions._connect() as conn:
            stale = [row[0] for row in conn.execute(
                "SELECT id FROM agent_command_jobs WHERE status IN ('running','foreground')")
                     if row[0] not in self._live]
            conn.executemany("UPDATE agent_command_jobs SET status='interrupted' WHERE id=?", ((key,) for key in stale))

    def recent(self, session: str) -> list[dict]:
        with self._lock, sessions._connect() as conn:
            rows = conn.execute("SELECT id, turn_id, status, substr(output, -4000) AS output FROM agent_command_jobs "
                                "WHERE session_id=? AND status!='foreground' "
                                "ORDER BY (status='running') DESC, rowid DESC LIMIT 50", (session,)).fetchall()
            return [{"id": row["id"], "turnId": row["turn_id"], "status": row["status"],
                     "output": self._live[row["id"]].preview if row["status"] == "running" and row["id"] in self._live
                     else row["output"]} for row in rows]

    def request_stop(self, session: str, key: str) -> bool:
        with self._lock:
            job = self._live.get(key)
            if job is None or job.session != session:
                return False
            job.stop.set()
            return True

    def tools(self, session: str):
        def owner():
            if tool_context.current()[0] != session:
                raise ValueError("工具所属会话已改变")

        def list_jobs(_args):
            owner()
            rows = self.recent(session)
            return ToolResult(True, "\n".join(f"{row['id']} {row['status']}" for row in rows) or "本会话没有命令作业。")

        def inspect(args, should_stop, *, cancel=False):
            owner()
            key = args.get("job_id")
            wait = 10 if cancel else args.get("wait_seconds", 0)
            if not isinstance(key, str) or type(wait) is not int or not 0 <= wait <= 60:
                return ToolResult(False, "", "作业 ID 或等待时限无效。")
            with self._lock:
                job = self._live.get(key)
                if job and job.session != session:
                    job = None
                if job and cancel:
                    job.stop.set()
            if job and wait:
                deadline = time.monotonic() + wait
                while not should_stop() and not job.done.is_set() and time.monotonic() < deadline:
                    job.done.wait(min(.1, max(0., deadline - time.monotonic())))
            with sessions._connect() as conn:
                row = conn.execute("SELECT status, output FROM agent_command_jobs WHERE id=? AND session_id=?",
                                   (key, session)).fetchone()
            if not row:
                return ToolResult(False, "", "本会话没有这个命令作业。")
            with self._lock:
                output = job.preview if job and row["status"] == "running" else row["output"]
            return ToolResult(True, f"{key} {row['status']}\n{output}".rstrip())

        key = {"job_id": {"type": "string", "description": "本会话的作业 ID"}}
        for name, description, props, handler in [
            ("job_list", "列出本会话最近的命令作业和状态。", {}, None),
            ("job_output", "查看本会话命令作业的状态和脱敏输出。可等待最多 60 秒。",
             {**key, "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 60}}, inspect),
            ("job_kill", "停止本会话指定的命令作业及其子进程。", key,
             lambda args, stop: inspect(args, stop, cancel=True)),
        ]:
            yield ToolSpec(name=name, description=description,
                           parameters={"type": "object", "properties": props,
                                       "required": ["job_id"] if props else [], "additionalProperties": False},
                           capabilities=ToolCapabilities(), untrusted_output=True,
                           handler=(lambda args, fn=handler: fn(args, lambda: False)) if handler else list_jobs,
                           cancellable_handler=handler)

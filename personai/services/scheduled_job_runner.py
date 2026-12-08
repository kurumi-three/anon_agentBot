"""Qt-free scheduled job trigger helper shared by Desktop and Web Workbench."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Optional

from personai.common.log import get_logger
from personai.workspace import scheduled_tasks

_log = get_logger("services.scheduled_job_runner")


def launch_scheduled_task_session(
    title: str,
    desc: str = "",
    *,
    job_id: str = "",
) -> str:
    """Start an isolated background scheduled task on AgentHost without polluting Workspace."""
    from personai.agent.harness import HarnessController, HarnessRuntime, HarnessSpec
    from personai.agent.host import get_agent_host
    from personai.tools.policy import load_tools_config
    from personai.workspace import task_service

    clean_title = str(title or "定时任务").strip() or "定时任务"
    clean_desc = str(desc or "").strip()
    objective = (
        f"{clean_title}\n\n{clean_desc}"
        if clean_desc and clean_desc != clean_title
        else clean_title
    )
    root = task_service._default_task_workspace("scheduler") or str(load_tools_config().workspace_root)
    preset = task_service._default_task_preset("chat_api")
    host = get_agent_host()
    harness = HarnessRuntime(controller=HarnessController(host=host))
    ws_tag = str(job_id or "job").strip() or "job"
    result = harness.start(
        HarnessSpec(
            objective=objective,
            title=clean_title,
            workspace_id=f"scheduler:{ws_tag}",
            runtime_kind="chat_api",
            approval_available=False,
            task_origin="scheduler",
            file_policy={"root": root, "preset": preset},
        )
    )
    return str(result.get("sessionId") or "")


def run_scheduled_job_now(
    job_id: str,
    *,
    coordinator: Any = None,
    path: Optional[Path] = None,
) -> dict[str, Any]:
    """Immediately record and execute a scheduled job without requiring Qt."""
    target = str(job_id or "").strip()
    if not target:
        return {"ok": False, "error": "缺少定时委托 ID"}

    jobs = scheduled_tasks.load_jobs(path)
    job = next((item for item in jobs if item.get("id") == target), None)
    if job is None:
        return {"ok": False, "error": "未找到该定时委托"}

    scheduled_tasks.record_run(target, path=path)
    refreshed = scheduled_tasks.list_enriched_jobs(path=path, seed_if_missing=False)

    action = job.get("action") or {}
    kind = str(action.get("kind") or "notify")
    name = str(job.get("name") or "定时委托")

    if kind == "notify":
        from personai.services.notification_service import notify

        title = str(action.get("title") or name or "提醒")
        body = str(action.get("body") or "")
        notify(title, body)
        return {
            "ok": True,
            "kind": kind,
            "jobs": refreshed,
            "message": f"已触发提醒：{title}",
        }

    if kind == "task":
        title = str(action.get("title") or name or "定时任务")
        desc = str(action.get("desc") or title)
        session_id = ""
        try:
            session_id = launch_scheduled_task_session(title, desc, job_id=target)
        except Exception:  # noqa: BLE001
            _log.warning("立即启动定时委托任务失败", exc_info=True)
        started = bool(session_id)
        return {
            "ok": True,
            "kind": kind,
            "jobs": refreshed,
            "sessionId": session_id,
            "started": started,
            "message": (
                f"已在后台启动定时委托「{title}」（不加入工作区）"
                if started
                else f"定时委托「{title}」启动失败"
            ),
        }

    if kind == "diary":
        def _work_diary() -> None:
            from personai.services.notification_service import notify

            try:
                from personai.memory import diary

                written = diary.write_diary()
                if written is not None:
                    notify("日记写好了", f"今天这篇存在 {written.name}")
            except Exception:  # noqa: BLE001
                _log.warning("手动触发写日记失败", exc_info=True)

        threading.Thread(target=_work_diary, name="sched-diary-now", daemon=True).start()
        return {
            "ok": True,
            "kind": kind,
            "jobs": refreshed,
            "message": f"已在后台开始撰写今日日记（{name}）",
        }

    if kind == "github_trending":
        def _work_trending() -> None:
            from personai.services.notification_service import notify

            try:
                from personai.learning import github_trending

                repos, digest = github_trending.collect_digest(
                    days=int(action.get("days") or 7),
                    min_stars=int(action.get("minStars") or 50),
                    language=str(action.get("language") or ""),
                    limit=int(action.get("count") or 5),
                )
                if repos:
                    notify(f"GitHub 热门 · {len(repos)} 个新项目", digest)
            except Exception:  # noqa: BLE001
                _log.warning("手动触发 GitHub 热门速报失败", exc_info=True)

        threading.Thread(target=_work_trending, name="sched-trending-now", daemon=True).start()
        return {
            "ok": True,
            "kind": kind,
            "jobs": refreshed,
            "message": f"已在后台拉取 GitHub 热门速报（{name}）",
        }

    if kind == "github_study":
        def _work_study() -> None:
            from personai.services.notification_service import notify

            try:
                from personai.learning import github_study
                from personai.services.model_access import get_model_service

                result = github_study.run_daily_study(
                    complete=get_model_service().complete_chat,
                    days=int(action.get("days") or 7),
                    min_stars=int(action.get("minStars") or 50),
                    language=str(action.get("language") or ""),
                )
                repo = result.get("repo")
                note = str(result.get("note") or "")
                if not result.get("error") and isinstance(repo, dict) and note:
                    notify(
                        f"读完了 {repo.get('fullName')}",
                        github_study.format_study_notice(repo, note),
                    )
            except Exception:  # noqa: BLE001
                _log.warning("手动触发项目精读失败", exc_info=True)

        threading.Thread(target=_work_study, name="sched-study-now", daemon=True).start()
        return {
            "ok": True,
            "kind": kind,
            "jobs": refreshed,
            "message": f"已在后台启动 GitHub 项目精读（{name}）",
        }

    return {"ok": False, "jobs": refreshed, "error": f"未知动作类型：{kind}"}


class HeadlessScheduler:
    """Qt-free 30-second background heartbeat for `personai serve`."""

    def __init__(self, coordinator: Any = None, *, interval_seconds: float = 30.0) -> None:
        self._coordinator = coordinator
        self._interval = max(5.0, float(interval_seconds))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        try:
            if not scheduled_tasks.load_jobs():
                seeded = scheduled_tasks.default_jobs()
                if seeded:
                    scheduled_tasks.save_jobs(seeded)
                    _log.info("已播下默认定时委托 %d 条", len(seeded))
        except Exception:  # noqa: BLE001
            _log.warning("无头模式播默认定时委托失败", exc_info=True)

        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="headless-scheduler", daemon=True)
        self._thread.start()
        _log.info("无头定时委托心跳已启动（每 %.0f 秒判定一次）", self._interval)

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def tick_once(self) -> list[str]:
        triggered: list[str] = []
        try:
            for job in scheduled_tasks.due_jobs():
                job_id = str(job.get("id") or "").strip()
                if not job_id:
                    continue
                run_scheduled_job_now(job_id, coordinator=self._coordinator)
                triggered.append(job_id)
            from personai.services import companion_life

            if companion_life.maybe_tick_bio_surf(coordinator=self._coordinator):
                triggered.append("bio-bili-surf")
        except Exception:  # noqa: BLE001
            _log.warning("无头定时委托本轮判定异常，已跳过", exc_info=True)
        return triggered

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            self.tick_once()


"""定时任务心跳：到点了就执行动作。

触发判定在 scheduled_tasks（纯逻辑，可单测）；这里只负责按分钟轮询、
把三种动作分派下去，并且**先记账再执行**——动作失败也算跑过，
避免一条坏任务在每一轮里反复重试。

开关：app-config `scheduler.enabled`，默认 true。
"""
from __future__ import annotations

import threading
from typing import Any, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from .. import scheduled_tasks
from ..config import load_app_config
from ..log import get_logger

_log = get_logger("services.scheduler")

_CHECK_INTERVAL_MS = 30_000  # 半分钟看一眼；真正频率由每条任务的 schedule 决定


def _scheduler_enabled() -> bool:
    cfg = load_app_config().get("scheduler")
    if not isinstance(cfg, dict):
        return True
    return bool(cfg.get("enabled", True))


class SchedulerService(QObject):
    """定时任务轮询。start() 后每 30 秒判定一次。"""

    # 后台线程要念话时经此信号弹回主线程：QMediaPlayer 只能在主线程用
    speak_requested = Signal(str)

    def __init__(
        self,
        workspace_manager: Any = None,
        pet: Any = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._workspace = workspace_manager
        self._pet = pet
        self._timer: Optional[QTimer] = None
        self._running: set[str] = set()  # 正在执行的 job id（diary 走后台线程）
        self._lock = threading.RLock()
        self.speak_requested.connect(self._speak_on_main_thread)

    def start(self) -> None:
        # 首次使用播下默认任务（每天写日记），已有则不动
        try:
            if not scheduled_tasks.load_jobs():
                seeded = scheduled_tasks.default_jobs()
                if seeded:
                    scheduled_tasks.save_jobs(seeded)
                    _log.info("已播下默认定时任务 %d 条", len(seeded))
        except Exception:  # noqa: BLE001
            _log.warning("播默认定时任务失败", exc_info=True)

        _log.info(
            "定时任务心跳启动（当前%s）", "开启" if _scheduler_enabled() else "关闭"
        )
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(_CHECK_INTERVAL_MS)

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    # ── 轮询 ──

    def _tick(self) -> None:
        try:
            if not _scheduler_enabled():
                return  # 设置页关掉后立即停摆
            for job in scheduled_tasks.due_jobs():
                job_id = str(job.get("id") or "")
                with self._lock:
                    if job_id in self._running:
                        continue
                # 先记账再执行：失败也算跑过，不在每轮里反复重试
                scheduled_tasks.record_run(job_id)
                self.run_job(job)
        except Exception:  # noqa: BLE001 — 心跳不能被单轮异常打死
            _log.warning("定时任务判定异常，跳过本轮", exc_info=True)

    # ── 动作分派（触发与动作解耦的落点）──

    def run_job(self, job: dict[str, Any]) -> None:
        action = job.get("action") or {}
        kind = str(action.get("kind") or "notify")
        name = str(job.get("name") or "定时任务")
        _log.info("定时任务触发：%s（%s）", name, kind)
        if kind == "notify":
            self._do_notify(action)
        elif kind == "diary":
            self._do_diary(job)
        elif kind == "task":
            self._do_task(action, name)
        elif kind == "github_trending":
            self._do_github_trending(job, action)
        elif kind == "github_study":
            self._do_github_study(job, action)

    def _do_notify(self, action: dict[str, Any]) -> None:
        from .notification_service import notify

        notify(
            str(action.get("title") or "提醒"),
            str(action.get("body") or ""),
        )

    def _do_diary(self, job: dict[str, Any]) -> None:
        """写日记要调模型，放后台线程，别卡住 Qt 主线程。"""
        job_id = str(job.get("id") or "")

        def work() -> None:
            from .notification_service import notify

            try:
                from .. import diary

                path = diary.write_diary()
            except Exception:  # noqa: BLE001
                _log.warning("定时写日记失败", exc_info=True)
                path = None
            finally:
                with self._lock:
                    self._running.discard(job_id)
            if path is not None:
                notify("日记写好了", f"今天这篇存在 {path.name}")

        with self._lock:
            self._running.add(job_id)
        threading.Thread(target=work, daemon=True).start()

    def _do_github_trending(self, job: dict[str, Any], action: dict[str, Any]) -> None:
        """查 GitHub 热门项目 → 通知（可选口头念一句）。走后台线程，别卡 UI。"""
        job_id = str(job.get("id") or "")

        def work() -> None:
            from .notification_service import notify

            try:
                from .. import github_trending

                repos, digest = github_trending.collect_digest(
                    days=int(action.get("days") or 7),
                    min_stars=int(action.get("minStars") or 50),
                    language=str(action.get("language") or ""),
                    limit=int(action.get("count") or 5),
                )
                if not repos:
                    return  # 没新项目就安静，不发空通知
                notify(f"GitHub 热门 · {len(repos)} 个新项目", digest)
                if action.get("speak"):
                    self.speak_requested.emit(github_trending.format_speech(repos))
            except Exception:  # noqa: BLE001
                _log.warning("GitHub 热门速报失败", exc_info=True)
            finally:
                with self._lock:
                    self._running.discard(job_id)

        with self._lock:
            self._running.add(job_id)
        threading.Thread(target=work, daemon=True).start()

    def _do_github_study(self, job: dict[str, Any], action: dict[str, Any]) -> None:
        """精读一个热门项目 → 笔记进知识库 + 通知摘要。后台线程（要调模型）。"""
        job_id = str(job.get("id") or "")

        def work() -> None:
            from .notification_service import notify

            try:
                from .. import github_study

                result = github_study.run_daily_study(
                    days=int(action.get("days") or 7),
                    min_stars=int(action.get("minStars") or 50),
                    language=str(action.get("language") or ""),
                )
                error = str(result.get("error") or "")
                repo = result.get("repo")
                note = str(result.get("note") or "")
                if error or not isinstance(repo, dict) or not note:
                    if error:
                        _log.info("今日精读未完成：%s", error)
                    return  # 没读成就安静，不发失败通知打扰用户
                notify(
                    f"读完了 {repo.get('fullName')}",
                    github_study.format_study_notice(repo, note),
                )
                if action.get("speak"):
                    self.speak_requested.emit(
                        github_study.format_study_speech(repo, note)
                    )
            except Exception:  # noqa: BLE001
                _log.warning("热门项目精读失败", exc_info=True)
            finally:
                with self._lock:
                    self._running.discard(job_id)

        with self._lock:
            self._running.add(job_id)
        threading.Thread(target=work, daemon=True).start()

    def _speak_on_main_thread(self, text: str) -> None:
        """让主桌宠念一句（主线程槽；有 pet 就走 TTS，没有就只记日志）。"""
        if not str(text or "").strip():
            return
        speak = getattr(self._pet, "pet_comment", None) if self._pet else None
        if callable(speak):
            speak(text)
        else:
            _log.info("（无桌宠可播报）%s", text)

    def _do_task(self, action: dict[str, Any], name: str) -> None:
        """建任务卡并（能绑到帮手时）自动开工——复用书桌笺那条路。"""
        if self._workspace is None:
            _log.warning("没有 workspace_manager，定时任务 %s 无法建卡", name)
            return
        try:
            from .. import members as members_store
            from .. import task_service

            task = task_service.create_task(
                str(action.get("title") or name),
                str(action.get("desc") or ""),
                source="scheduler",
            )
            task_id = str(task.get("id") or "")
            member_ids = [
                mid
                for mid in (action.get("memberIds") or [])
                if members_store.get_member(str(mid)) is not None
            ]
            if not member_ids:
                members = members_store.list_members()
                member_ids = [str(members[0].get("id"))] if members else []
            for member_id in member_ids:
                self._workspace.attach_member_to_task(member_id, task_id)
            started = bool(self._workspace.start_canvas_task(task_id))
            _log.info(
                "定时任务 %s → 任务 %s（%s）",
                name,
                task_id,
                "已开工" if started else "留在任务列表",
            )
        except Exception:  # noqa: BLE001
            _log.warning("定时任务建卡失败", exc_info=True)

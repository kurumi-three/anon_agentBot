"""定时任务存储 + 到点判定（借鉴 HanaAgent：触发与动作解耦）。

一条定时任务 = **什么时候触发** + **做什么**，两者独立：

    {"id", "name", "schedule": {...}, "action": {"kind": "notify"|"diary"|"task", ...}}

动作三种，按代价从轻到重：
  * notify —— 直接发系统通知，不动模型（喝水提醒这类）
  * diary  —— 写今天的日记
  * task   —— 建任务卡交给帮手干（唯一会烧 token 的）

触发支持 daily（每天 HH:MM）与 interval（每 N 分钟）。**错过不堆积**：
关机一整天再开机只补跑一次，不会把攒下的十几次一起放出来。

存储：`.personai/scheduled-tasks.json`
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from personai.config import atomic_write_json, get_personai_dir
from personai.common.log import get_logger

_log = get_logger("scheduled_tasks")

ACTION_KINDS = ("notify", "diary", "task", "github_trending", "github_study")
SCHEDULE_KINDS = ("daily", "weekly", "interval")

# weekday: 0=周一 … 6=周日（与 datetime.weekday() 一致）
WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

# 错过多久之内还值得补跑：超过这个窗口就直接跳到下一个周期
CATCHUP_WINDOW_MINUTES = 120

_lock = threading.RLock()


def _store_path() -> Path:
    return get_personai_dir() / "scheduled-tasks.json"


def _now_iso(now: Optional[datetime] = None) -> str:
    return (now or datetime.now()).isoformat(timespec="seconds")


def _parse_hhmm(value: Any) -> tuple[int, int]:
    """"09:30" → (9, 30)。非法值回落 09:00。"""
    raw = str(value or "").strip()
    try:
        hour_s, _, minute_s = raw.partition(":")
        hour = max(0, min(int(hour_s), 23))
        minute = max(0, min(int(minute_s), 59))
        return hour, minute
    except (TypeError, ValueError):
        return 9, 0


def normalize_job(raw: Any) -> Optional[dict[str, Any]]:
    """把一条读到的任务修整成合法结构；缺关键字段返回 None。"""
    if not isinstance(raw, dict):
        return None
    schedule = raw.get("schedule")
    schedule = schedule if isinstance(schedule, dict) else {}
    kind = str(schedule.get("kind") or "daily")
    if kind not in SCHEDULE_KINDS:
        kind = "daily"
    normalized_schedule: dict[str, Any] = {"kind": kind}
    if kind == "daily":
        hour, minute = _parse_hhmm(schedule.get("at"))
        normalized_schedule["at"] = f"{hour:02d}:{minute:02d}"
    elif kind == "weekly":
        hour, minute = _parse_hhmm(schedule.get("at"))
        normalized_schedule["at"] = f"{hour:02d}:{minute:02d}"
        try:
            weekday = int(schedule.get("weekday"))
        except (TypeError, ValueError):
            weekday = 0  # 缺省周一
        normalized_schedule["weekday"] = max(0, min(weekday, 6))
    else:
        try:
            minutes = int(schedule.get("everyMinutes") or 60)
        except (TypeError, ValueError):
            minutes = 60
        normalized_schedule["everyMinutes"] = max(5, min(minutes, 24 * 60))

    action = raw.get("action")
    action = action if isinstance(action, dict) else {}
    action_kind = str(action.get("kind") or "notify")
    if action_kind not in ACTION_KINDS:
        action_kind = "notify"
    normalized_action: dict[str, Any] = {"kind": action_kind}
    if action_kind == "notify":
        normalized_action["title"] = str(action.get("title") or "提醒")[:64]
        normalized_action["body"] = str(action.get("body") or "")[:240]
    elif action_kind == "task":
        normalized_action["title"] = str(action.get("title") or "定时任务")[:80]
        normalized_action["desc"] = str(action.get("desc") or "")[:2000]
        member_ids = action.get("memberIds")
        normalized_action["memberIds"] = (
            [str(x).strip() for x in member_ids if str(x).strip()]
            if isinstance(member_ids, list)
            else []
        )
    elif action_kind in ("github_trending", "github_study"):
        try:
            days = int(action.get("days") or 7)
        except (TypeError, ValueError):
            days = 7
        try:
            min_stars = int(action.get("minStars") or 50)
        except (TypeError, ValueError):
            min_stars = 50
        try:
            count = int(action.get("count") or 5)
        except (TypeError, ValueError):
            count = 5
        normalized_action["days"] = max(1, min(days, 90))
        normalized_action["minStars"] = max(0, min(min_stars, 100_000))
        normalized_action["count"] = max(1, min(count, 10))
        normalized_action["language"] = str(action.get("language") or "").strip()[:30]
        # speak=True 时桌宠还会口头念一句（默认只发通知，不打扰）
        normalized_action["speak"] = bool(action.get("speak", False))

    return {
        "id": str(raw.get("id") or f"job-{uuid.uuid4().hex[:12]}"),
        "name": str(raw.get("name") or "未命名定时任务")[:80],
        "enabled": bool(raw.get("enabled", True)),
        "schedule": normalized_schedule,
        "action": normalized_action,
        "lastRunAt": str(raw.get("lastRunAt") or ""),
        "createdAt": str(raw.get("createdAt") or _now_iso()),
    }


def load_jobs(path: Optional[Path] = None) -> list[dict[str, Any]]:
    import json

    p = path or _store_path()
    try:
        data = json.loads(p.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []
    raw_jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(raw_jobs, list):
        return []
    return [job for job in (normalize_job(item) for item in raw_jobs) if job]


def save_jobs(jobs: list[dict[str, Any]], path: Optional[Path] = None) -> None:
    with _lock:
        atomic_write_json(path or _store_path(), {"jobs": jobs})


def add_job(
    name: str,
    schedule: dict[str, Any],
    action: dict[str, Any],
    *,
    path: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    job = normalize_job({"name": name, "schedule": schedule, "action": action})
    if job is None:
        return None
    with _lock:
        jobs = load_jobs(path)
        jobs.append(job)
        save_jobs(jobs, path)
    return job


def remove_job(job_id: str, *, path: Optional[Path] = None) -> bool:
    target = str(job_id or "").strip()
    with _lock:
        jobs = load_jobs(path)
        remaining = [job for job in jobs if job.get("id") != target]
        if len(remaining) == len(jobs):
            return False
        save_jobs(remaining, path)
    return True


def record_run(job_id: str, *, now: Optional[datetime] = None, path: Optional[Path] = None) -> None:
    stamp = _now_iso(now)
    with _lock:
        jobs = load_jobs(path)
        for job in jobs:
            if job.get("id") == str(job_id or ""):
                job["lastRunAt"] = stamp
                break
        save_jobs(jobs, path)


def _parse_last_run(job: dict[str, Any]) -> Optional[datetime]:
    raw = str(job.get("lastRunAt") or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def job_due(job: dict[str, Any], *, now: Optional[datetime] = None) -> bool:
    """这条任务现在该不该跑。

    daily：今天到点了且今天还没跑过；错过超过 CATCHUP_WINDOW_MINUTES 不再补。
    weekly：只在指定星期几判定，其余同 daily。
    interval：距上次达到间隔即可；从未跑过则等一个完整间隔（避免开机即触发）。
    """
    if not job.get("enabled", True):
        return False
    current = now or datetime.now()
    schedule = job.get("schedule") or {}
    last_run = _parse_last_run(job)
    kind = str(schedule.get("kind"))

    if kind == "interval":
        try:
            minutes = int(schedule.get("everyMinutes") or 60)
        except (TypeError, ValueError):
            minutes = 60
        if last_run is None:
            return False  # 首次交给下一个整间隔，开机不炸
        return (current - last_run).total_seconds() >= max(5, minutes) * 60

    if kind == "weekly":
        try:
            weekday = int(schedule.get("weekday") or 0)
        except (TypeError, ValueError):
            weekday = 0
        if current.weekday() != max(0, min(weekday, 6)):
            return False  # 不是那天，直接不考虑

    hour, minute = _parse_hhmm(schedule.get("at"))
    scheduled_today = current.replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    if current < scheduled_today:
        return False
    if last_run is not None and last_run >= scheduled_today:
        return False  # 今天这一班已经跑过
    # 错过太久就不补了（关机一天再开机只会跳过，不会连炸）
    return (current - scheduled_today) <= timedelta(minutes=CATCHUP_WINDOW_MINUTES)


def due_jobs(
    jobs: Optional[list[dict[str, Any]]] = None,
    *,
    now: Optional[datetime] = None,
    path: Optional[Path] = None,
) -> list[dict[str, Any]]:
    source = jobs if jobs is not None else load_jobs(path)
    return [job for job in source if job_due(job, now=now)]


def default_jobs() -> list[dict[str, Any]]:
    """首次使用播下的默认任务：每天睡前写日记（开着，动作最轻）。"""
    seeded = normalize_job(
        {
            "name": "每天写日记",
            "schedule": {"kind": "daily", "at": "23:20"},
            "action": {"kind": "diary"},
        }
    )
    return [seeded] if seeded else []

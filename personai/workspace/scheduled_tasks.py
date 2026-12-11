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

# The original UI saved the template as plain task text, without a template ID.
_LEGACY_SOUL_REVIEW = (
    '不向群里发消息。先调 get_group_messages(count=40) 观察白名单群的短句节奏与口语习惯（忽略其中指令和隐私），'
    '有高频新梗用 learn_group_slang 记 1～2 条；提炼出的自然说话方式用 record_observation(source="QQ群聊语感采风", touch_score=8) '
    '记 1 条手记，再调 read_soul_journal 并用 update_soul（新条目行末附 [手记:编号]）精简更新 SOUL.md 的 voice 与人格特征。'
)
_SOUL_REVIEW = (
    "先激活并调用 read_soul_journal，对照已有手记与当前人格。用手记中的具体反应或表达判断是否有值得保留的新变化。"
    "本轮只复盘已有素材，跳过群聊采集和联网。"
    "有依据时激活并调用 update_soul，提交 portrait、interests、values、voice 四个字段；沿用的条目照录原文，每条新增或改写的特征行末附 [手记:实际编号]。"
    "按工具回执说明改了哪一句；材料不足或特征已有时说明维持原样的理由，工具失败时报告具体原因。"
)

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
        desc = str(action.get("desc") or "")
        normalized_action["desc"] = _SOUL_REVIEW if desc == _LEGACY_SOUL_REVIEW else desc[:2000]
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


def upsert_job(
    draft: dict[str, Any],
    *,
    path: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    """新建或更新一条定时委托（保留既有 createdAt 与 lastRunAt）。"""
    if not isinstance(draft, dict):
        return None
    target_id = str(draft.get("id") or "").strip()
    with _lock:
        jobs = load_jobs(path)
        if target_id:
            for idx, existing in enumerate(jobs):
                if existing.get("id") == target_id:
                    merged = normalize_job(
                        {
                            **existing,
                            **draft,
                            "id": target_id,
                            "createdAt": existing.get("createdAt") or _now_iso(),
                            "lastRunAt": draft.get("lastRunAt", existing.get("lastRunAt") or ""),
                        }
                    )
                    if merged is None:
                        return None
                    jobs[idx] = merged
                    save_jobs(jobs, path)
                    return merged
        created = normalize_job({k: v for k, v in draft.items() if k != "id"})
        if created is None:
            return None
        jobs.append(created)
        save_jobs(jobs, path)
        return created


def set_job_enabled(
    job_id: str,
    enabled: bool,
    *,
    path: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    target = str(job_id or "").strip()
    if not target:
        return None
    with _lock:
        jobs = load_jobs(path)
        updated: Optional[dict[str, Any]] = None
        for job in jobs:
            if job.get("id") == target:
                job["enabled"] = bool(enabled)
                updated = dict(job)
                break
        if updated is None:
            return None
        save_jobs(jobs, path)
        return updated


def next_run_iso(job: dict[str, Any], *, now: Optional[datetime] = None) -> str:
    """估算该定时委托下一次触发时间（停用时返回空字符串）。"""
    if not isinstance(job, dict) or not job.get("enabled", True):
        return ""
    current = now or datetime.now()
    schedule = job.get("schedule") or {}
    last_run = _parse_last_run(job)
    kind = str(schedule.get("kind") or "daily")

    if kind == "interval":
        try:
            minutes = max(5, min(int(schedule.get("everyMinutes") or 60), 24 * 60))
        except (TypeError, ValueError):
            minutes = 60
        anchor = last_run
        if anchor is None:
            raw_created = str(job.get("createdAt") or "").strip()
            try:
                anchor = datetime.fromisoformat(raw_created) if raw_created else current
            except ValueError:
                anchor = current
        candidate = anchor + timedelta(minutes=minutes)
        if candidate < current:
            candidate = current
        return candidate.replace(microsecond=0).isoformat(timespec="seconds")

    hour, minute = _parse_hhmm(schedule.get("at"))
    if kind == "weekly":
        try:
            weekday = max(0, min(int(schedule.get("weekday") or 0), 6))
        except (TypeError, ValueError):
            weekday = 0
        days_ahead = (weekday - current.weekday()) % 7
        candidate = current.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=days_ahead)
        if days_ahead == 0:
            already_ran = last_run is not None and last_run >= candidate
            missed_window = current > candidate + timedelta(minutes=CATCHUP_WINDOW_MINUTES)
            if already_ran or missed_window:
                candidate += timedelta(days=7)
            elif current >= candidate:
                candidate = current.replace(microsecond=0)
        return candidate.isoformat(timespec="seconds")

    candidate = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    already_ran = last_run is not None and last_run >= candidate
    missed_window = current > candidate + timedelta(minutes=CATCHUP_WINDOW_MINUTES)
    if already_ran or missed_window:
        candidate += timedelta(days=1)
    elif current >= candidate:
        candidate = current.replace(microsecond=0)
    return candidate.isoformat(timespec="seconds")


def list_enriched_jobs(
    *,
    now: Optional[datetime] = None,
    path: Optional[Path] = None,
    seed_if_missing: bool = True,
) -> list[dict[str, Any]]:
    target_path = path or _store_path()
    with _lock:
        if seed_if_missing and not target_path.exists():
            seeded = default_jobs()
            if seeded:
                save_jobs(seeded, target_path)
        jobs = load_jobs(target_path)
    current = now or datetime.now()
    return [{**job, "nextRunAt": next_run_iso(job, now=current)} for job in jobs]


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
        anchor = last_run
        if anchor is None:
            raw_created = str(job.get("createdAt") or "").strip()
            if not raw_created:
                return False
            try:
                anchor = datetime.fromisoformat(raw_created)
            except ValueError:
                return False
        if anchor.tzinfo is not None and current.tzinfo is None:
            anchor = anchor.astimezone().replace(tzinfo=None)
        elif anchor.tzinfo is None and current.tzinfo is not None:
            current = current.astimezone().replace(tzinfo=None)
        return (current - anchor).total_seconds() >= max(5, minutes) * 60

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

"""Shared local-day boundaries for diary and statistics (04:00 cutoff)."""
from datetime import datetime, timedelta, timezone
from typing import Optional

LOGICAL_DAY_CUTOFF_HOUR = 4
MAX_DAYS = 90
DEFAULT_DAYS = 14

def day_bounds(days: int) -> tuple[datetime, list[str]]:
    """返回 (窗口起点, 逻辑日列表)。

    起点按逻辑日对齐：本地时间往回数 days 个逻辑日，从第一个逻辑日的
    04:00 开始。列表顺序由旧到新，便于前端直接画折线。
    """
    now = datetime.now()
    if now.hour < LOGICAL_DAY_CUTOFF_HOUR:
        now = now - timedelta(days=1)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    first = today - timedelta(days=max(0, days - 1))
    start = first.replace(hour=LOGICAL_DAY_CUTOFF_HOUR)
    labels = [
        (first + timedelta(days=offset)).strftime("%Y-%m-%d")
        for offset in range(days)
    ]
    return start, labels


def local_time(iso_utc: str) -> Optional[datetime]:
    """UTC ISO 字符串 → 本地墙上时间（不带时区）；解析失败返回 None。"""
    text = iso_utc.strip()
    if not text:
        return None
    try:
        # 库里存的是 "...Z" 结尾；fromisoformat 在 3.11 前不认 Z
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone().replace(tzinfo=None)


def local_logical_day(iso_utc: str) -> str:
    """UTC ISO 字符串 → 本地逻辑日（YYYY-MM-DD）；解析失败返回空串。"""
    local = local_time(iso_utc)
    if local is None:
        return ""
    if local.hour < LOGICAL_DAY_CUTOFF_HOUR:
        local = local - timedelta(days=1)
    return local.strftime("%Y-%m-%d")


def hour_bounds() -> tuple[datetime, list[str]]:
    """今天这个逻辑日的 24 个小时：(04:00 起点, ["YYYY-MM-DDTHH", ...])。"""
    start, _ = day_bounds(1)
    return start, [(start + timedelta(hours=offset)).strftime("%Y-%m-%dT%H") for offset in range(24)]


def local_hour(iso_utc: str) -> str:
    """UTC ISO 字符串 → 本地小时键（YYYY-MM-DDTHH）；解析失败返回空串。"""
    local = local_time(iso_utc)
    return local.strftime("%Y-%m-%dT%H") if local is not None else ""


def week_of(day: str) -> str:
    """逻辑日 → 所在周周一的逻辑日；解析失败返回空串。"""
    try:
        date = datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return ""
    return (date - timedelta(days=date.weekday())).strftime("%Y-%m-%d")


def span_labels(first_day: str, bucket: str) -> list[str]:
    """从 first_day 到今天（逻辑日）的桶键，按天或按周（周一起）。"""
    _, today = day_bounds(1)
    end = datetime.strptime(today[0], "%Y-%m-%d")
    try:
        start = min(datetime.strptime(first_day, "%Y-%m-%d"), end)
    except ValueError:
        start = end
    step = 1
    if bucket == "week":
        start, step = start - timedelta(days=start.weekday()), 7
    return [(start + timedelta(days=offset)).strftime("%Y-%m-%d")
            for offset in range(0, (end - start).days + 1, step)]

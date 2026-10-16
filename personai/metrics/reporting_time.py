"""Shared local-day boundaries for diary and statistics (04:00 cutoff)."""
from datetime import datetime, timedelta, timezone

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


def local_logical_day(iso_utc: str) -> str:
    """UTC ISO 字符串 → 本地逻辑日（YYYY-MM-DD）；解析失败返回空串。"""
    text = iso_utc.strip()
    if not text:
        return ""
    try:
        # 库里存的是 "...Z" 结尾；fromisoformat 在 3.11 前不认 Z
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    local = parsed.astimezone()
    if local.hour < LOGICAL_DAY_CUTOFF_HOUR:
        local = local - timedelta(days=1)
    return local.strftime("%Y-%m-%d")


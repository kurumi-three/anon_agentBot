"""桌宠空间的统计聚合。

供 React 仪表盘页使用。数字大多已在别处算好（agent_sessions.session_counts、
task_service.task_snapshot），这里只补**时间序列**这一块——此前没有任何
按天/按小时的聚合，只有带时间戳的明细行。

时间口径：数据库存的是真 UTC（agent_sessions._now_iso 用 datetime.now(timezone.utc)），
但分桶一律换算到**本地时间**，且沿用 diary 的逻辑日定义（凌晨 4 点前算前一天）。
这样仪表盘的「今天」和日记里的「今天」是同一个意思，不会各说一套。

一个已知的数据缺陷：prune_old_sessions() 会按龄删除终态会话并级联删除
消息/工具记录，所以历史桶会随清理而变短。图表因此是「现存数据」的视图，
不是完整历史。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from personai.agent import sessions as agent_sessions
from personai.metrics.reporting_time import DEFAULT_DAYS, MAX_DAYS, day_bounds as _day_bounds, local_logical_day as _local_logical_day
from personai.common.log import get_logger

_log = get_logger("stats")

# 工具耗时统计忽略明显异常的样本（超时重试等会拉高均值到无意义的量级）
_MAX_DURATION_MS = 10 * 60 * 1000


def _workspace_session_exclusion(alias: str) -> str:
    """Hide private pet small-talk sessions from the work dashboard aggregates."""
    return (
        "NOT EXISTS (SELECT 1 FROM agent_harness_specs h "
        f"WHERE h.session_id = {alias}.id AND "
        "CASE WHEN json_valid(h.spec_json) THEN "
        "json_extract(h.spec_json, '$.conversation.channel') ELSE '' END = 'pet')"
    )


def _to_day_map(rows: list[sqlite3.Row], column: str = "created_at") -> dict[str, int]:
    """把 UTC 时间戳行换算成本地逻辑日并计数。

    在 Python 侧换算而不是 SQL 里 substr()：SQLite 的内置日期函数默认按 UTC，
    用它分桶会把本地凌晨的记录归到前一天（东八区偏 8 小时）。
    """
    counts: dict[str, int] = {}
    for row in rows:
        raw = str(row[column] or "")
        day = _local_logical_day(raw)
        if day:
            counts[day] = counts.get(day, 0) + 1
    return counts


def _fetch(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    """容错的查询：表不存在（新装用户还没跑过该功能）时返回空列表。

    注意 agent_session_evaluations 的建表只在**写路径**上发生
    （agent_evaluation._ensure_schema 由 begin/update/delete 触发），
    所以全新数据目录里这张表可能还不存在。若在这里整体失败，
    仪表盘会把「还没数据」误报成全部为 0，看起来像统计坏了。

    日志用 debug 而非 warning：快照是 150ms 防抖推送的，若用 warning，
    新装用户会持续刷屏。
    """
    try:
        return list(conn.execute(sql, params).fetchall())
    except sqlite3.OperationalError as exc:
        _log.debug("统计查询跳过（%s）: %s", exc, sql.strip().split("\n")[0])
        return []


def _tool_rows(conn: sqlite3.Connection, since_iso: str) -> list[sqlite3.Row]:
    return _fetch(
        conn,
        """
        SELECT e.tool_name, e.status, e.duration_ms, e.created_at
        FROM agent_tool_executions e
        JOIN agent_sessions s ON s.id = e.session_id
        WHERE e.created_at >= ? AND """ + _workspace_session_exclusion("s"),
        (since_iso,),
    )


def _evaluation_rows(conn: sqlite3.Connection, since_iso: str) -> list[sqlite3.Row]:
    return _fetch(
        conn,
        """
        SELECT e.status, e.created_at
        FROM agent_session_evaluations e
        JOIN agent_sessions s ON s.id = e.session_id
        WHERE e.created_at >= ? AND """ + _workspace_session_exclusion("s"),
        (since_iso,),
    )


def _message_rows(conn: sqlite3.Connection, since_iso: str) -> list[sqlite3.Row]:
    return _fetch(
        conn,
        """
        SELECT m.created_at
        FROM agent_messages m
        JOIN agent_sessions s ON s.id = m.session_id
        WHERE m.created_at >= ? AND """ + _workspace_session_exclusion("s"),
        (since_iso,),
    )


def _session_rows(conn: sqlite3.Connection, since_iso: str) -> list[sqlite3.Row]:
    return _fetch(
        conn,
        """
        SELECT s.created_at, s.status
        FROM agent_sessions s
        WHERE s.created_at >= ? AND """ + _workspace_session_exclusion("s"),
        (since_iso,),
    )


def _tool_breakdown(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    """按工具聚合：调用次数、失败数、平均耗时。按调用次数降序。"""
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = str(row["tool_name"] or "unknown")
        bucket = buckets.setdefault(
            name, {"toolName": name, "runs": 0, "failures": 0, "_totalMs": 0, "_timed": 0}
        )
        bucket["runs"] += 1
        if str(row["status"] or "") in {"failed", "error", "interrupted"}:
            bucket["failures"] += 1
        duration = row["duration_ms"]
        if isinstance(duration, (int, float)) and 0 <= duration <= _MAX_DURATION_MS:
            bucket["_totalMs"] += float(duration)
            bucket["_timed"] += 1

    tools = []
    for bucket in buckets.values():
        timed = bucket.pop("_timed")
        total = bucket.pop("_totalMs")
        bucket["avgDurationMs"] = round(total / timed) if timed else None
        tools.append(bucket)
    tools.sort(key=lambda item: (-item["runs"], item["toolName"]))
    return tools


def stats_overview(days: int = DEFAULT_DAYS) -> dict[str, Any]:
    """仪表盘所需的全部统计。

    返回结构：
        {
          "generatedAt": ISO,
          "days": int,
          "totals": {"sessions","messages","toolCalls","toolFailures","evaluations"},
          "series": [{"day","sessions","messages","toolCalls","toolFailures"}],
          "tools": [{"toolName","runs","failures","avgDurationMs"}],
          "evaluations": {"accepted","rejected","blocked","evaluating","total"},
        }

    取不到数据时返回零值结构而不是抛异常——仪表盘缺数比崩掉好。
    """
    days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    start, labels = _day_bounds(days)
    start_iso = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    empty = {
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "days": days,
        "totals": {
            "sessions": 0,
            "messages": 0,
            "toolCalls": 0,
            "toolFailures": 0,
            "evaluations": 0,
        },
        "series": [
            {
                "day": day,
                "sessions": 0,
                "messages": 0,
                "toolCalls": 0,
                "toolFailures": 0,
            }
            for day in labels
        ],
        "tools": [],
        "evaluations": {
            "accepted": 0,
            "rejected": 0,
            "blocked": 0,
            "evaluating": 0,
            "total": 0,
        },
    }

    try:
        # 与既有计数共享同一个只读事务；query_only 保证不会误写
        with agent_sessions.read_snapshot():
            conn = agent_sessions.snapshot_connection()
            if conn is None:
                return empty
            session_rows = _session_rows(conn, start_iso)
            message_rows = _message_rows(conn, start_iso)
            tool_rows = _tool_rows(conn, start_iso)
            eval_rows = _evaluation_rows(conn, start_iso)
    except Exception:  # noqa: BLE001
        _log.warning("统计聚合失败，返回空结构", exc_info=True)
        return empty

    session_days = _to_day_map(session_rows)
    message_days = _to_day_map(message_rows)
    eval_days = _to_day_map(eval_rows)

    tool_days: dict[str, int] = {}
    tool_failure_days: dict[str, int] = {}
    for row in tool_rows:
        day = _local_logical_day(str(row["created_at"] or ""))
        if not day:
            continue
        tool_days[day] = tool_days.get(day, 0) + 1
        if str(row["status"] or "") in {"failed", "error", "interrupted"}:
            tool_failure_days[day] = tool_failure_days.get(day, 0) + 1

    evaluations = {"accepted": 0, "rejected": 0, "blocked": 0, "evaluating": 0}
    for row in eval_rows:
        status = str(row["status"] or "")
        if status in evaluations:
            evaluations[status] += 1

    failures_total = sum(tool_failure_days.values())
    series = [
        {
            "day": day,
            "sessions": session_days.get(day, 0),
            "messages": message_days.get(day, 0),
            "toolCalls": tool_days.get(day, 0),
            "toolFailures": tool_failure_days.get(day, 0),
        }
        for day in labels
    ]

    return {
        "generatedAt": empty["generatedAt"],
        "days": days,
        "totals": {
            "sessions": sum(session_days.values()),
            "messages": sum(message_days.values()),
            "toolCalls": sum(tool_days.values()),
            "toolFailures": failures_total,
            "evaluations": sum(evaluations.values()),
        },
        "series": series,
        "tools": _tool_breakdown(tool_rows),
        "evaluations": {**evaluations, "total": sum(evaluations.values())},
    }

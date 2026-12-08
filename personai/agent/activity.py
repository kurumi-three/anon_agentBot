"""Read persisted owner activity without starting runtimes or loading UI services."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from typing import Any

from personai.agent import sessions, tool_context
from personai.channels import plugin_channels
from personai.common.log import get_logger
from personai.common.redaction import redact_text
from personai.plugins import package_hooks
from personai.tools.types import ToolResult

_log = get_logger("agent.activity")


@sessions.read_snapshot()
def recent_sessions(*, owner_workspace: str, exclude_session: str, query: str = "",
                    day: str = "", limit: int = 8) -> dict:
    """Filter by durable ownership before limiting, including old conversations updated recently."""
    with sessions._connect() as conn:
        rows = conn.execute("""
            WITH activity AS (
                SELECT s.*, t.id AS turn_id, t.status AS turn_status,
                    max(julianday(s.updated_at), coalesce(
                        (SELECT max(julianday(updated_at)) FROM agent_tool_executions
                         WHERE session_id=s.id AND turn_id=t.id), julianday(s.updated_at))) AS activity_jd,
                    CASE WHEN t.status IN ('submitted', 'running', 'waiting', 'settling')
                         OR (t.id IS NULL AND s.status IN ('running', 'pausing', 'paused'))
                         THEN 1 ELSE 0 END AS active,
                    coalesce((SELECT m.content FROM agent_messages m
                              WHERE m.session_id=s.id AND m.turn_id=t.id
                                AND m.role='assistant' AND m.kind='response'
                              ORDER BY m.version DESC LIMIT 1), '') AS result,
                    coalesce(json_extract(h.spec_json, '$.conversation.channel'), '') AS channel
                FROM agent_sessions s
                JOIN agent_harness_specs h ON h.session_id=s.id AND json_valid(h.spec_json)
                LEFT JOIN agent_turns t ON t.id=(
                    SELECT id FROM agent_turns WHERE session_id=s.id ORDER BY rowid DESC LIMIT 1)
                WHERE s.parent_session_id='' AND s.id != :current
                  AND coalesce(json_extract(h.spec_json, '$.conversation.senderId'), '')=''
                  AND coalesce(json_extract(h.spec_json, '$.conversation.groupId'), '')=''
                  AND (
                    (s.workspace_id NOT LIKE 'qq:%' AND
                        (json_extract(h.spec_json, '$.conversation.channel') IN ('desktop', 'pet')
                         OR (coalesce(json_extract(h.spec_json, '$.conversation.channel'), '')=''
                             AND json_extract(h.spec_json, '$.taskOrigin') IN ('manual', 'scheduler'))))
                    OR (:owner != '' AND s.workspace_id=:owner
                        AND json_extract(h.spec_json, '$.conversation.channel')='qq')
                  )
            )
            SELECT *, strftime('%Y-%m-%dT%H:%M:%fZ', activity_jd) AS activity_at FROM activity
            WHERE (:day='' OR date(activity_jd, 'localtime')=:day
                   OR (active=1 AND :day=date('now', 'localtime')))
              AND (:query='' OR instr(lower(title || ' ' || topic || ' ' || result), lower(:query)) > 0)
            ORDER BY active DESC, activity_jd DESC, id DESC LIMIT :limit
        """, {"current": exclude_session, "owner": owner_workspace,
              "day": day, "query": query, "limit": limit + 1}).fetchall()
        items = []
        for row in rows[:limit]:
            steps = conn.execute("""SELECT tool_name AS name, status, error, executed
                FROM agent_tool_executions WHERE session_id=? AND turn_id=?
                ORDER BY sequence DESC LIMIT 3""", (row['id'], row['turn_id'])).fetchall()
            items.append({
                "sessionId": row['id'], "title": redact_text(row['title'] or row['topic'], limit=200),
                "kind": row['kind'], "channel": row['channel'],
                "status": row['status'], "turnStatus": row['turn_status'] or "",
                "active": bool(row['active']), "updatedAt": row['activity_at'],
                "latestReply": redact_text(row['result'], limit=900),
                "recentTools": [{"name": step['name'], "status": step['status'],
                                 "executed": None if step['executed'] is None else bool(step['executed']),
                                 "error": redact_text(step['error'], limit=180)} for step in reversed(steps)],
            })
    return {"items": items, "hasMore": len(rows) > limit}


def _owner_scope() -> tuple[str, str]:
    session_id, _ = tool_context.current()
    session = sessions.get_session(session_id) or {}
    spec = sessions.get_harness_spec(session_id) or {}
    profile = spec.get("conversation") or {}
    owner = package_hooks.owner_namespace("qq")
    if session.get("parent_session_id") or not isinstance(profile, dict):
        raise ValueError("活动查询需要在本人主会话中执行")
    workspace = str(session.get("workspace_id") or "")
    if workspace.startswith("qq:") or profile.get("channel") == "qq":
        if (plugin_channels.registered("qq") is None or not owner or workspace != owner
                or not plugin_channels.owner_candidate(session_id)):
            raise ValueError("只有当前绑定的 QQ 主人私聊可以查询私人活动")
    elif (profile.get("senderId") or profile.get("groupId")
          or not (profile.get("channel") in {"desktop", "pet"}
                  or (not profile and spec.get("taskOrigin") in {"manual", "scheduler"}))):
        raise ValueError("当前会话没有查询私人活动的权限")
    return session_id, owner


def _arguments(args: dict[str, Any]) -> tuple[str, str, str, int]:
    if set(args) - {"source", "query", "date", "limit"}:
        raise ValueError("活动查询只接受 source、query、date、limit")
    source = args.get("source", "all")
    query = args.get("query", "")
    raw_day = args.get("date", "")
    limit = args.get("limit", 8)
    if source not in ("all", "tasks", "bilibili", "journal"):
        raise ValueError("source 应为 all、tasks、bilibili 或 journal")
    if not isinstance(query, str) or len(query) > 160:
        raise ValueError("query 应为不超过 160 字的关键词")
    if not isinstance(raw_day, str):
        raise ValueError("date 应为 today、yesterday 或 YYYY-MM-DD")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit 应为 1 至 20 的整数")
    today = datetime.now().astimezone().date()
    day = {"today": today.isoformat(), "yesterday": (today - timedelta(days=1)).isoformat()}.get(raw_day, raw_day)
    if day and (len(day) != 10 or date.fromisoformat(day).isoformat() != day):
        raise ValueError("date 应为 today、yesterday 或 YYYY-MM-DD")
    return source, query.strip(), day, limit


def _select(rows: list[dict], *, timestamp: str, fields: tuple[str, ...],
            query: str, day: str, limit: int) -> dict:
    selected = []
    for row in rows:
        raw_time = str(row.get(timestamp) or "")
        try:
            local_day = datetime.fromisoformat(raw_time.replace("Z", "+00:00")).astimezone().date().isoformat()
        except ValueError:
            local_day = ""
        if day and local_day != day:
            continue
        if query and query.casefold() not in " ".join(str(row.get(key) or "") for key in fields).casefold():
            continue
        item = {key: redact_text(row.get(key), limit=600) for key in fields}
        item[timestamp] = redact_text(raw_time, limit=40)
        selected.append(item)
        if len(selected) > limit:
            break
    return {"items": selected[:limit], "hasMore": len(selected) > limit}


def tool_get_recent_activity(args: dict[str, Any]) -> ToolResult:
    try:
        session_id, owner = _owner_scope()
        source, query, day, limit = _arguments(args)
    except (ValueError, TypeError) as exc:
        return ToolResult(False, "", error=str(exc))

    from personai.learning import bilibili_surf
    from personai.memory import diary_store, soul

    options = {"query": query, "day": day, "limit": limit}
    readers = {
        "tasks": lambda: recent_sessions(owner_workspace=owner, exclude_session=session_id, **options),
        "videos": lambda: _select(bilibili_surf.list_watch_footprints(limit=bilibili_surf.MAX_FOOTPRINTS, strict=True),
            timestamp="watchedAt", fields=("bvid", "title", "author", "url", "visualSummary", "myActions"), **options),
        "observations": lambda: _select(soul.list_observations(limit=soul.MAX_OBSERVATIONS, strict=True),
            timestamp="createdAt", fields=("source", "summary", "reaction"), **options),
        "diaries": lambda: _select(diary_store.list_diaries(limit=90, strict=True),
            timestamp="day", fields=("content",), **options),
    }
    groups = {"all": tuple(readers), "tasks": ("tasks",),
              "bilibili": ("videos", "observations"), "journal": ("observations", "diaries")}
    report: dict[str, Any] = {
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "date": day, "query": query,
        "recordScope": "当前后端保存的本人会话、任务与日常记录。日期使用后端本地时区，任务日期按最新活动，日记按文件所属日。",
        "interpretation": "任务最新回复是助手当时的回答，结合状态与工具记录判断进度。视频足迹可能仅记录互动。"
                          "未查到记录时说明未查到；读取失败时说明暂时无法查询。随笔与日记只代表已保存的内容。",
        "retention": {"videos": bilibili_surf.MAX_FOOTPRINTS, "observations": soul.MAX_OBSERVATIONS, "diaries": 90},
        "sections": {},
    }
    successful = 0
    for name in groups[source]:
        try:
            report["sections"][name] = {"available": True, **readers[name]()}
            successful += 1
        except Exception as exc:  # A failed store must not hide other available activity.
            _log.warning("活动来源 %s 读取失败 (%s)", name, type(exc).__name__)
            report["sections"][name] = {"available": False, "error": "该来源暂时无法读取"}
    try:
        # Recheck cancellation and owner changes before returning private records.
        if _owner_scope() != (session_id, owner):
            raise ValueError("活动查询期间主人绑定已变化，请重新查询")
    except ValueError as exc:
        return ToolResult(False, "", error=str(exc))
    if not successful:
        return ToolResult(False, "", error="活动记录暂时无法读取，请稍后重试")
    content = json.dumps(report, ensure_ascii=False)
    # Keep the JSON complete within the normal tool-result budget.
    while len(content) > 12000:
        sections = [part for part in report["sections"].values() if part.get("items")]
        largest = max(sections, key=lambda part: len(json.dumps(part["items"], ensure_ascii=False)))
        largest["items"].pop()
        largest["hasMore"] = True
        report["outputLimited"] = True
        content = json.dumps(report, ensure_ascii=False)
    return ToolResult(True, content)



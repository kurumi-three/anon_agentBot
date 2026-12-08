"""Headless task service used by desktop UI and future API servers."""
from __future__ import annotations

from typing import Any, Iterable, Optional

from personai.common import event_bus
from personai.learning import growth
from personai.workspace import workspace_tasks
from personai.common.log import get_logger

_log = get_logger("task_service")


_swept_legacy_surf = False
_swept_legacy_scheduler = False


def sweep_legacy_scheduler_tasks() -> int:
    """Remove non-running historical scheduler cards from workspace_tasks once per process."""
    global _swept_legacy_scheduler
    if _swept_legacy_scheduler:
        return 0
    _swept_legacy_scheduler = True
    items = workspace_tasks.list_tasks()
    stale_ids = [
        str(t.get("id") or "")
        for t in items
        if str(t.get("origin") or "") == "scheduler"
        and str(t.get("status") or "").lower() != "running"
        and t.get("id")
    ]
    for tid in stale_ids:
        workspace_tasks.remove_task(tid)
    return len(stale_ids)


def list_tasks() -> list[dict]:
    global _swept_legacy_surf
    items = workspace_tasks.list_tasks()
    if not _swept_legacy_surf:
        _swept_legacy_surf = True
        stale_ids = [
            str(t.get("id") or "")
            for t in items
            if str(t.get("title") or "").strip() == "B站自主逛片观察与学习总结"
            and str(t.get("status") or "").lower() != "running"
            and t.get("id")
        ]
        if stale_ids:
            for tid in stale_ids:
                workspace_tasks.remove_task(tid)
            items = workspace_tasks.list_tasks()
    return [
        t for t in items
        if str(t.get("title") or "").strip() != "B站自主逛片观察与学习总结"
    ]


def get_task(task_id: str) -> Optional[dict]:
    task_id = str(task_id or "").strip()
    return next((task for task in list_tasks() if task.get("id") == task_id), None)


# The event-bus source of each creator, and the origin recorded on the task.
# Only the pet space's own creation entry is "manual" (decision 0009).
_ORIGINS = {"desktop": "manual", "scheduler": "scheduler", "desk": "desk", "agent_api": "agent_api"}


def _default_task_preset(runtime_kind: str) -> str:
    from personai.config import load_app_config

    cfg = load_app_config()
    tools = cfg.get("tools") if isinstance(cfg, dict) else None
    raw = str(tools.get("defaultPermissionPreset") or "workspace-write").strip() if isinstance(tools, dict) else "workspace-write"
    allow_full = isinstance(tools, dict) and tools.get("allowFullAccess") is True
    if raw == "danger-full-access":
        return "danger-full-access" if allow_full and runtime_kind != "codex_cli" else "workspace-write"
    if raw in ("read-only", "workspace-write"):
        return raw
    return "workspace-write"


def _default_task_workspace(source: str) -> str:
    if source not in ("scheduler", "desk", "agent_api"):
        return ""
    from pathlib import Path
    from personai.workspace import workspaces

    active = workspaces.get_active()
    path = str((active or {}).get("path") or "").strip()
    if path and Path(path).is_dir():
        return path
    return ""


def create_task(
    title: str = "",
    desc: str = "",
    *,
    pos: Optional[list] = None,
    source: str = "task_service",
    task_contract: Optional[dict] = None,
    plan_first: bool = False,
    runtime_kind: str = "chat_api",
    workspace_root: str = "",
    file_preset: str = "",
) -> dict:
    resolved_preset = file_preset or _default_task_preset(runtime_kind)
    resolved_root = workspace_root or _default_task_workspace(source)
    task = workspace_tasks.add_task(title, desc, pos=pos, task_contract=task_contract, plan_first=plan_first,
                                    runtime_kind=runtime_kind, workspace_root=resolved_root,
                                    file_preset=resolved_preset, approval_available=source != "scheduler",
                                    origin=_ORIGINS.get(source, "unknown"))
    event_bus.publish(
        "task.created",
        {"task": dict(task)},
        source=source,
    )
    return task


def update_task(
    task_id: str,
    *,
    source: str = "task_service",
    **fields: Any,
) -> Optional[dict]:
    task = workspace_tasks.update_task(task_id, **fields)
    if task is not None:
        event_bus.publish(
            "task.updated",
            {"task": dict(task), "changedFields": sorted(fields)},
            source=source,
        )
    return task


def mark_running(
    task_id: str,
    *,
    member_ids: Optional[Iterable[str]] = None,
    source: str = "task_service",
) -> Optional[dict]:
    task = get_task(task_id)
    if task is None:
        return None
    runtime_task = dict(task)
    runtime_task["status"] = "running"
    runtime_task["running"] = True
    event_bus.publish(
        "task.started",
        {
            "task": runtime_task,
            "memberIds": _member_ids(member_ids),
        },
        source=source,
    )
    return runtime_task


def complete_task(
    task_id: str,
    result: str,
    *,
    member_ids: Optional[Iterable[str]] = None,
    source: str = "task_service",
) -> Optional[dict]:
    current = get_task(task_id)
    if current is None:
        return None
    task = workspace_tasks.update_task(task_id, result=result, status="done")
    if task is None:
        return None
    members = _member_ids(member_ids)
    _record_growth(task, outcome="done", member_ids=members)
    event_bus.publish(
        "task.completed",
        {"task": dict(task), "memberIds": members},
        source=source,
    )
    return task


def fail_task(
    task_id: str,
    error: str,
    *,
    member_ids: Optional[Iterable[str]] = None,
    source: str = "task_service",
) -> Optional[dict]:
    current = get_task(task_id)
    if current is None:
        return None
    task = workspace_tasks.update_task(task_id, result=error, status="error")
    if task is None:
        return None
    members = _member_ids(member_ids)
    _record_growth(task, outcome="error", member_ids=members)
    event_bus.publish(
        "task.failed",
        {"task": dict(task), "memberIds": members},
        source=source,
    )
    return task


def stop_task(
    task_id: str,
    *,
    reason: str = "",
    source: str = "task_service",
) -> Optional[dict]:
    task = get_task(task_id)
    if task is None:
        return None
    event_bus.publish(
        "task.stopped",
        {"task": dict(task), "reason": str(reason or "")},
        source=source,
    )
    return task


def remove_task(task_id: str, *, source: str = "task_service") -> bool:
    task = get_task(task_id)
    if task is None:
        return False
    workspace_tasks.remove_task(task_id)
    event_bus.publish(
        "task.removed",
        {"taskId": task_id, "task": dict(task)},
        source=source,
    )
    return True


def task_snapshot() -> dict:
    tasks = list_tasks()
    return {
        "tasks": tasks,
        "counts": {
            "total": len(tasks),
            "pending": sum(item.get("status") == "pending" for item in tasks),
            "done": sum(item.get("status") == "done" for item in tasks),
            "error": sum(item.get("status") == "error" for item in tasks),
        },
    }


def _member_ids(values: Optional[Iterable[str]]) -> list[str]:
    out: list[str] = []
    for value in values or []:
        member_id = str(value or "").strip()
        if member_id and member_id not in out:
            out.append(member_id)
    return out


def _record_growth(task: dict, *, outcome: str, member_ids: list[str]) -> None:
    try:
        growth.record_task_outcome(
            str(task.get("id") or ""),
            title=str(task.get("title") or ""),
            goal=str(task.get("desc") or ""),
            outcome=outcome,
            result=str(task.get("result") or ""),
            member_ids=member_ids,
            source="task_service",
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning(f"Growth outcome record failed: {exc}")

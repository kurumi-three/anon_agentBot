"""桌宠空间委托存储。

委托是桌宠空间里的一等实体。这里只管持久化；运行编排由
workspace_manager.py 负责，界面由 React 桌宠空间消费。

存储:`.personai/workspace-tasks.json`
  {"tasks": [{"id", "title", "desc", "status", "result", "memberIds", ...}]}

状态机:pending → running → done/error。**running 永不落盘**——进程中断后
「进行中」无意义,加载时一律归一化回 pending,update_task 也拒写 running。
能力帮手绑定通过 memberIds 持久化；它们是能力配置，不是独立桌面宠物。
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from personai.config import atomic_write_json, get_personai_dir
from personai.agent.contract import normalize_contract

# 可持久化的任务状态(running 是纯运行时状态,故不在此列)
_PERSISTED_STATUSES = {"pending", "done", "error"}
_DEFAULT_POS = [200, 200]
# 编辑白名单:update_task 只接受这些字段
_EDITABLE_FIELDS = {
    "title",
    "desc",
    "status",
    "result",
    "memberIds",
    "pos",
    "lodgePos",
}
_RUNNERS = {"chat_api", "codex_cli"}
# Who created a task. Recorded by the host at creation and never editable: only
# "manual" (created by the user in the pet space) counts as the owner's own
# task (decision 0009). Anything else, and tasks saved before this field
# existed, are "unknown" unless the creator said otherwise.
TASK_ORIGINS = {"manual", "scheduler", "desk", "agent_api", "unknown"}
_FILE_PRESETS = {"read-only", "workspace-write", "danger-full-access"}
_store_lock = threading.RLock()


def _store_path() -> Path:
    return get_personai_dir() / "workspace-tasks.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _coerce_pos(value) -> list[int]:
    """位置统一成 [x, y] 两个 int;形状不对回默认位置。"""
    if (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(isinstance(v, (int, float)) for v in value)
    ):
        return [int(value[0]), int(value[1])]
    return list(_DEFAULT_POS)


def _coerce_optional_pos(value) -> Optional[list[int]]:
    if value is None:
        return None
    return _coerce_pos(value)


def _coerce_member_ids(value) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        member_id = str(item or "").strip()
        if member_id and member_id not in out:
            out.append(member_id)
    return out


def _normalize(task) -> Optional[dict]:
    """把一条读到的任务修整到当前结构;没有 id 的条目丢弃。"""
    if not isinstance(task, dict) or not task.get("id"):
        return None
    status = task.get("status")
    if status not in _PERSISTED_STATUSES:
        status = "pending"  # 含遗留 running / 未知状态
    raw_runtime = task.get("runtimeKind")
    runtime_kind = raw_runtime if isinstance(raw_runtime, str) and raw_runtime in _RUNNERS else "chat_api"
    raw_preset = task.get("filePreset")
    file_preset = raw_preset if isinstance(raw_preset, str) and raw_preset in _FILE_PRESETS else "read-only"
    return {
        "id": str(task["id"]),
        "title": str(task.get("title") or ""),
        "desc": str(task.get("desc") or ""),
        **({"planReview": task["planReview"] if isinstance(task["planReview"], dict)
            else {"status": "invalid", "revision": 0}} if "planReview" in task else {}),
        **({"taskContract": normalize_contract(task["taskContract"])} if task.get("taskContract") else {}),
        "runtimeKind": runtime_kind,
        "approvalAvailable": task.get("approvalAvailable", True) is True,
        "origin": task.get("origin") if task.get("origin") in TASK_ORIGINS else "unknown",
        "workspaceRoot": str(task.get("workspaceRoot") or ""),
        "filePreset": file_preset,
        "status": status,
        "result": str(task.get("result") or ""),
        "memberIds": _coerce_member_ids(task.get("memberIds")),
        "pos": _coerce_pos(task.get("pos")),
        "lodgePos": _coerce_optional_pos(task.get("lodgePos")),
        "createdAt": str(task.get("createdAt") or _now_iso()),
        "updatedAt": str(task.get("updatedAt") or _now_iso()),
    }


def _load() -> list[dict]:
    try:
        data = json.loads(_store_path().read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []
    raw = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    out = []
    for t in raw:
        cleaned = _normalize(t)
        if cleaned is not None:
            out.append(cleaned)
    return out


def _save(tasks: list[dict]) -> None:
    atomic_write_json(_store_path(), {"tasks": tasks})


def list_tasks() -> list[dict]:
    """全部任务(已归一化;遗留 running 已回 pending)。"""
    with _store_lock:
        return _load()


def add_task(title: str = "", desc: str = "", pos: Optional[list] = None, *, task_contract: Optional[dict] = None, plan_first: bool = False,
             runtime_kind: str = "chat_api", workspace_root: str = "", file_preset: str = "read-only", approval_available: bool = True,
             origin: str = "unknown") -> dict:
    """新建任务,返回完整条目。标题可以为空(用户先摆卡后填内容)。"""
    now = _now_iso()
    contract = normalize_contract(task_contract)
    if type(approval_available) is not bool:
        raise ValueError("approval_available must be a boolean")
    if not isinstance(plan_first, bool):
        raise ValueError("plan_first must be a boolean")
    if runtime_kind not in _RUNNERS or file_preset not in _FILE_PRESETS:
        raise ValueError("Unsupported task runtime or file permission")
    if runtime_kind == "codex_cli" and file_preset == "danger-full-access":
        raise ValueError("Unsupported task runtime or file permission")
    if origin not in TASK_ORIGINS:
        raise ValueError("Unsupported task origin")
    normalized_root = str(workspace_root or "").strip()
    if len(normalized_root) > 2048:
        raise ValueError("工作区路径过长")
    entry = {
        "id": f"task-{uuid.uuid4().hex[:8]}",
        "title": (title or "").strip(),
        "desc": (desc or "").strip(),
        **({"taskContract": contract} if contract else {}),
        "runtimeKind": runtime_kind,
        "approvalAvailable": approval_available,
        "origin": origin,
        "workspaceRoot": normalized_root,
        "filePreset": file_preset,
        **({"planReview": {"status": "pending", "revision": 0}} if plan_first else {}),
        "status": "pending",
        "result": "",
        "memberIds": [],
        "pos": _coerce_pos(pos),
        "lodgePos": None,
        "createdAt": now,
        "updatedAt": now,
    }
    with _store_lock:
        tasks = _load()
        tasks.append(entry)
        _save(tasks)
    return entry


def update_task(task_id: str, **fields) -> Optional[dict]:
    """按白名单更新任务字段,返回更新后的条目;id 不存在返回 None。

    status="running" 会被静默丢弃(运行态不落盘),其余字段照常更新。
    """
    with _store_lock:
        tasks = _load()
        for task in tasks:
            if task["id"] != task_id:
                continue
            changed = False
            for key, value in fields.items():
                if key not in _EDITABLE_FIELDS:
                    continue
                if key == "status" and value not in _PERSISTED_STATUSES:
                    continue
                if key == "pos":
                    value = _coerce_pos(value)
                if key == "lodgePos":
                    value = _coerce_optional_pos(value)
                if key == "memberIds":
                    value = _coerce_member_ids(value)
                task[key] = value
                changed = True
            if changed:
                task["updatedAt"] = _now_iso()
                _save(tasks)
            return dict(task)
    return None


def remove_task(task_id: str) -> None:
    """删除任务;id 不存在时静默(幂等)。"""
    with _store_lock:
        tasks = _load()
        remaining = [t for t in tasks if t["id"] != task_id]
        if len(remaining) != len(tasks):
            _save(remaining)

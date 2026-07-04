"""桌面任务卡存储（工作模式）。

参考 OpenCove 的空间任务模型:任务是工作区里的一等实体,和桌宠一样摆在桌面上。
用户在任务卡上写任务、把桌宠连上去、点开始;连 1 只宠是独立执行,连 ≥2 只是
圆桌讨论。这里只管持久化,卡片 UI 在 task_card.py,编排在 workspace_manager.py。

存储:`.personai/workspace-tasks.json`
  {"tasks": [{"id", "title", "desc", "status", "result", "pos", "createdAt", "updatedAt"}]}

状态机:pending → running → done/error。**running 永不落盘**——进程中断后
「进行中」无意义,加载时一律归一化回 pending,update_task 也拒写 running。
连到任务上的宠不持久化(宠本身就是会话级的)。
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .config import get_personai_dir

# 可持久化的任务状态(running 是纯运行时状态,故不在此列)
_PERSISTED_STATUSES = {"pending", "done", "error"}
_DEFAULT_POS = [200, 200]
# 编辑白名单:update_task 只接受这些字段
_EDITABLE_FIELDS = {"title", "desc", "status", "result", "pos"}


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


def _normalize(task) -> Optional[dict]:
    """把一条读到的任务修整到当前结构;没有 id 的条目丢弃。"""
    if not isinstance(task, dict) or not task.get("id"):
        return None
    status = task.get("status")
    if status not in _PERSISTED_STATUSES:
        status = "pending"  # 含遗留 running / 未知状态
    return {
        "id": str(task["id"]),
        "title": str(task.get("title") or ""),
        "desc": str(task.get("desc") or ""),
        "status": status,
        "result": str(task.get("result") or ""),
        "pos": _coerce_pos(task.get("pos")),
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
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"tasks": tasks}, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def list_tasks() -> list[dict]:
    """全部任务(已归一化;遗留 running 已回 pending)。"""
    return _load()


def add_task(title: str = "", desc: str = "", pos: Optional[list] = None) -> dict:
    """新建任务,返回完整条目。标题可以为空(用户先摆卡后填内容)。"""
    now = _now_iso()
    entry = {
        "id": f"task-{uuid.uuid4().hex[:8]}",
        "title": (title or "").strip(),
        "desc": (desc or "").strip(),
        "status": "pending",
        "result": "",
        "pos": _coerce_pos(pos),
        "createdAt": now,
        "updatedAt": now,
    }
    tasks = _load()
    tasks.append(entry)
    _save(tasks)
    return entry


def update_task(task_id: str, **fields) -> Optional[dict]:
    """按白名单更新任务字段,返回更新后的条目;id 不存在返回 None。

    status="running" 会被静默丢弃(运行态不落盘),其余字段照常更新。
    """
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
            task[key] = value
            changed = True
        if changed:
            task["updatedAt"] = _now_iso()
            _save(tasks)
        return dict(task)
    return None


def remove_task(task_id: str) -> None:
    """删除任务;id 不存在时静默(幂等)。"""
    tasks = _load()
    remaining = [t for t in tasks if t["id"] != task_id]
    if len(remaining) != len(tasks):
        _save(remaining)

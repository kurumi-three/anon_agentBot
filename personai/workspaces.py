"""项目工作区（领域无关）。

参考 Open Cowork 的模型：桌宠不是只盯着自己这个目录，而是维护一组**项目工作区**，
每个工作区有自己的路径；用户切换「当前活跃项目」后，code_watcher 监听的就是那个
真实项目，工作上下文 / 项目名都跟着走。桌宠跟着你在不同项目间走。

存储：`.personai/workspaces.json`
  {
    "workspaces": [{"id", "name", "path", "createdAt"}],
    "activeId": "<id 或 null>"
  }

设计：
- 同一时刻只有一个活跃项目（code-context.json 是单文件，切换时重启 watcher、
  快照随之刷新）。多项目「同时」协同留到以后再说，先把「能帮我真正的项目」跑通。
- path 不存在 / 重复时拒绝添加。删除活跃项目会自动把活跃项目转移到列表里下一个。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .config import get_personai_dir


def _store_path() -> Path:
    return get_personai_dir() / "workspaces.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _empty_store() -> dict:
    return {"workspaces": [], "activeId": None}


def _load() -> dict:
    try:
        data = json.loads(_store_path().read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return _empty_store()
    if not isinstance(data, dict):
        return _empty_store()
    ws = data.get("workspaces")
    if not isinstance(ws, list):
        ws = []
    clean = [w for w in ws if isinstance(w, dict) and w.get("id") and w.get("path")]
    active = data.get("activeId")
    if active not in {w["id"] for w in clean}:
        active = clean[0]["id"] if clean else None
    return {"workspaces": clean, "activeId": active}


def _save(store: dict) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def _slug(name: str) -> str:
    s = re.sub(r"[^\w\-]+", "-", name.strip().lower()).strip("-")
    return s or "project"


def list_workspaces() -> list[dict]:
    """返回工作区列表（每个含 id/name/path/createdAt + is_active 标记）。"""
    store = _load()
    active = store["activeId"]
    out = []
    for w in store["workspaces"]:
        out.append({**w, "is_active": w["id"] == active})
    return out


def get_active() -> Optional[dict]:
    """当前活跃工作区；没有配置任何项目时返回 None。"""
    store = _load()
    if not store["activeId"]:
        return None
    for w in store["workspaces"]:
        if w["id"] == store["activeId"]:
            return w
    return None


def active_watch_dir() -> Optional[str]:
    """当前活跃项目的目录（存在才返回）。watcher 据此决定监听谁。"""
    w = get_active()
    if not w:
        return None
    p = Path(w["path"])
    return str(p) if p.is_dir() else None


def add_workspace(path: str, name: Optional[str] = None) -> dict:
    """添加一个项目工作区。路径不存在 / 已存在则抛 ValueError。首个添加的自动设为活跃。"""
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        raise ValueError(f"目录不存在：{p}")

    store = _load()
    for w in store["workspaces"]:
        if Path(w["path"]).resolve() == p:
            raise ValueError(f"项目已存在：{p.name}")

    display = (name or p.name).strip() or p.name
    base_id = _slug(display)
    existing_ids = {w["id"] for w in store["workspaces"]}
    wid = base_id
    i = 2
    while wid in existing_ids:
        wid = f"{base_id}-{i}"
        i += 1

    entry = {"id": wid, "name": display, "path": str(p), "createdAt": _now_iso()}
    store["workspaces"].append(entry)
    if not store["activeId"]:
        store["activeId"] = wid
    _save(store)
    return entry


def remove_workspace(workspace_id: str) -> None:
    """删除工作区。若删的是活跃项目，活跃项目转移到剩余列表的第一个（或 None）。"""
    store = _load()
    store["workspaces"] = [w for w in store["workspaces"] if w["id"] != workspace_id]
    if store["activeId"] == workspace_id:
        store["activeId"] = store["workspaces"][0]["id"] if store["workspaces"] else None
    _save(store)


def set_active(workspace_id: str) -> bool:
    """切换当前活跃项目。id 不存在返回 False。"""
    store = _load()
    if workspace_id not in {w["id"] for w in store["workspaces"]}:
        return False
    store["activeId"] = workspace_id
    _save(store)
    return True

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

from personai.config import atomic_write_json, get_personai_dir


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
    atomic_write_json(_store_path(), store)


def _slug(name: str) -> str:
    s = re.sub(r"[^\w\-]+", "-", name.strip().lower()).strip("-")
    return s or "project"


_INVALID_DIR_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def default_workspaces_root() -> Path:
    """托管新建工作空间的默认父目录（不主动创建，直到用户新建工作空间）。"""
    return (Path.home() / "PersonAI-Workspaces").resolve()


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


def ensure_workspace(path: str, name: Optional[str] = None, *, activate: bool = True) -> dict:
    """确保目录已登记到工作区列表；已存在则复用，可选设为当前活跃工作区。"""
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        raise ValueError(f"目录不存在：{p}")

    store = _load()
    for w in store["workspaces"]:
        try:
            same = Path(w["path"]).resolve() == p
        except OSError:
            same = w["path"] == str(p)
        if same:
            if activate and store["activeId"] != w["id"]:
                store["activeId"] = w["id"]
                _save(store)
            return {**w, "is_active": store["activeId"] == w["id"]}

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
    if activate or not store["activeId"]:
        store["activeId"] = wid
    _save(store)
    return {**entry, "is_active": store["activeId"] == wid}


def create_workspace(
    name: str,
    parent_dir: Optional[str] = None,
    *,
    activate: bool = True,
    validator=None,
) -> dict:
    """新建本地工作空间文件夹并自动登记。

    validator 若提供，签名为 (path_str) -> (resolved_path | None, error_reason)，
    用于在保留空目录前校验安全策略；未通过时清理刚建的空目录。
    """
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("请输入工作空间名称")
    if len(clean_name) > 80:
        raise ValueError("工作空间名称请控制在 80 个字符以内")
    if clean_name in {".", ".."} or clean_name.endswith((".", " ")) or _INVALID_DIR_CHARS.search(clean_name):
        raise ValueError("工作空间名称不能包含路径分隔符或系统保留字符")

    if parent_dir and str(parent_dir).strip():
        parent = Path(str(parent_dir).strip()).expanduser().resolve()
        if not parent.is_dir():
            raise ValueError(f"存放目录不存在：{parent}")
    else:
        parent = default_workspaces_root()
        parent.mkdir(parents=True, exist_ok=True)

    target = (parent / clean_name).resolve()
    if target.parent != parent:
        raise ValueError("工作空间名称无效")
    if target.exists():
        raise ValueError(f"目录已存在：{target}，请换个名称或直接打开本地文件夹")

    target.mkdir(parents=False, exist_ok=False)
    try:
        if validator is not None:
            checked, reason = validator(str(target))
            if checked is None:
                raise ValueError(reason or "该目录不能用作工作空间")
            target = checked
        return ensure_workspace(str(target), clean_name, activate=activate)
    except Exception:
        try:
            target.rmdir()
        except OSError:
            pass
        raise

"""待审改动的持久化:.personai/self-edits/<id>.json(元数据) + <id>.patch(改动本体)。"""
from __future__ import annotations

import json
import re
import secrets
import time
from pathlib import Path
from typing import Any, Optional

from ..config import atomic_write_json, get_personai_dir

STATUS_PENDING = "pending"    # 等用户审查
STATUS_APPLIED = "applied"    # 已打回主工作区
STATUS_REJECTED = "rejected"  # 用户拒绝
STATUS_FAILED = "failed"      # 管线失败(含未开启/CLI 报错/改动过大)
STATUS_EMPTY = "empty"        # CLI 认为无需改动

_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _safe_id(task_id: str) -> str:
    """id 会拼进文件路径,来自终端参数时必须防目录穿越。"""
    tid = str(task_id or "").strip()
    if not tid or not _ID_RE.match(tid):
        raise ValueError(f"非法的改动 id: {task_id!r}")
    return tid


def selfedit_dir() -> Path:
    d = get_personai_dir() / "self-edits"
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_task_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)


def record_path(task_id: str) -> Path:
    return selfedit_dir() / f"{_safe_id(task_id)}.json"


def patch_path(task_id: str) -> Path:
    return selfedit_dir() / f"{_safe_id(task_id)}.patch"


def save_record(record: dict[str, Any]) -> None:
    atomic_write_json(record_path(str(record["id"])), record)


def load_record(task_id: str) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(record_path(task_id).read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def list_records() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in selfedit_dir().glob("*.json"):
        try:
            data = json.loads(p.read_text("utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(data, dict):
            out.append(data)
    out.sort(key=lambda r: str(r.get("createdAt") or ""), reverse=True)
    return out

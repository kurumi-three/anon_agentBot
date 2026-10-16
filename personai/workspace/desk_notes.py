"""书桌笺（借鉴 HanaAgent 的「书桌 + 笺」）：`.personai/desk/` 是你和帮手的异步协作区。

往里丢一张 .md / .txt 便签，巡检服务（DeskWatcherService）会把它变成任务卡、
绑定帮手、自动开工；跑完后把结果追加到 `desk/done/` 里的同名文件。
这样即使不打开桌宠空间界面，扔个文件就能派活。

便签写法：
    @调研帮手            ← 可选：第一行用 @名字 点名（可多行 @ 点多人 = 协作讨论）
    # 查一下 trafilatura  ← 可选：# 标题；没有就取第一行文字/文件名
    正文随便写，整个文件都会作为任务描述交给帮手。

本模块只有纯逻辑（解析/扫描/归档/状态），不碰 Qt——巡检编排在
services/desk_watcher_service.py。所有函数接显式路径，方便单测。
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional

from personai.config import atomic_write_json, get_personai_dir
from personai.common.log import get_logger

_log = get_logger("desk_notes")

DESK_DIR_NAME = "desk"
DONE_DIR_NAME = "done"
STATE_FILE_NAME = "desk-state.json"
NOTE_SUFFIXES = {".md", ".txt"}

# 标题最长这么多字符；再长就是正文不是标题
_TITLE_CLIP = 60

_state_lock = threading.RLock()


# ── 路径 ──


def get_desk_dir() -> Path:
    """书桌目录（含 done/ 子目录），不存在则创建。"""
    desk = get_personai_dir() / DESK_DIR_NAME
    (desk / DONE_DIR_NAME).mkdir(parents=True, exist_ok=True)
    return desk


def _state_path() -> Path:
    return get_personai_dir() / STATE_FILE_NAME


# ── 便签解析 ──


def parse_note(text: str, filename: str = "") -> dict[str, Any]:
    """便签文本 → {"title", "desc", "member_names"}。

    行首 @名字 只在文件开头连续出现时算点名（正文里的 @ 不误伤）；
    标题优先级：# 标题行 > 第一句正文 > 文件名。
    """
    raw = str(text or "")
    lines = raw.splitlines()

    member_names: list[str] = []
    body_start = 0
    for line in lines:
        stripped = line.strip()
        if not stripped:
            body_start += 1
            continue
        if stripped.startswith("@"):
            # 一行可点多人：@甲 @乙 / @甲、乙 / @甲,乙
            for chunk in re.split(r"[@,，、\s]+", stripped):
                name = chunk.strip()
                if name and name not in member_names:
                    member_names.append(name)
            body_start += 1
            continue
        break

    body_lines = lines[body_start:]
    body = "\n".join(body_lines).strip()

    title = ""
    for line in body_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
        else:
            title = stripped
        break
    if not title:
        title = Path(filename).stem if filename else ""
    if len(title) > _TITLE_CLIP:
        title = title[:_TITLE_CLIP] + "…"

    return {
        "title": title or "书桌便签任务",
        "desc": body or title,
        "member_names": member_names,
    }


def resolve_members(member_names: list[str], members: list[dict]) -> list[str]:
    """点名 → memberId 列表。精确名优先，其次包含匹配；谁都没点/没中 → 第一个帮手。"""
    if not members:
        return []
    ids: list[str] = []
    for name in member_names:
        key = str(name or "").strip().casefold()
        if not key:
            continue
        hit = next(
            (m for m in members if str(m.get("name") or "").casefold() == key),
            None,
        ) or next(
            (m for m in members if key in str(m.get("name") or "").casefold()),
            None,
        )
        if hit is not None:
            member_id = str(hit.get("id") or "")
            if member_id and member_id not in ids:
                ids.append(member_id)
        else:
            _log.warning("便签点名 %r 没有匹配到帮手", name)
    if not ids:
        first_id = str(members[0].get("id") or "")
        if first_id:
            ids.append(first_id)
    return ids


# ── 扫描 / 归档 ──


def scan_new_notes(
    desk: Path, processed: set[str], *, min_age_seconds: float = 0.0
) -> list[Path]:
    """书桌根目录里还没处理过的便签（按修改时间排序，先来先做）。

    min_age_seconds > 0 时跳过刚改动过的文件——用户可能还在写/还在拷贝。
    """
    if not desk.is_dir():
        return []
    now = time.time()
    notes = []
    for p in desk.iterdir():
        if not (
            p.is_file()
            and p.suffix.lower() in NOTE_SUFFIXES
            and not p.name.startswith(".")
            and p.stem.lower() != "readme"  # 书桌说明文件不是便签
            and p.name not in processed
        ):
            continue
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if min_age_seconds > 0 and now - mtime < min_age_seconds:
            continue
        notes.append((mtime, p))
    notes.sort(key=lambda item: item[0])
    return [p for _, p in notes]


def archive_note(desk: Path, note: Path) -> Path:
    """把便签挪进 done/，重名自动加序号。返回归档后的路径。"""
    done = desk / DONE_DIR_NAME
    done.mkdir(parents=True, exist_ok=True)
    target = done / note.name
    counter = 1
    while target.exists():
        target = done / f"{note.stem}-{counter}{note.suffix}"
        counter += 1
    note.replace(target)
    return target


def append_result(archived: Path, result: str, *, ok: bool) -> bool:
    """任务跑完后把结果追加到归档便签末尾。"""
    if not archived.is_file():
        return False
    header = "结果" if ok else "失败"
    block = f"\n\n---\n\n## {header}\n\n{str(result or '').strip()}\n"
    try:
        with archived.open("a", encoding="utf-8") as f:
            f.write(block)
        return True
    except OSError as e:
        _log.warning("写便签结果失败 %s: %s", archived.name, e)
        return False


# ── 状态（便签 ↔ 任务 的映射，重启后仍能回填结果）──


def load_state(path: Optional[Path] = None) -> dict[str, Any]:
    p = path or _state_path()
    try:
        data = json.loads(p.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {"notes": {}}
    if not isinstance(data, dict) or not isinstance(data.get("notes"), dict):
        return {"notes": {}}
    return data


def save_state(state: dict[str, Any], path: Optional[Path] = None) -> None:
    with _state_lock:
        atomic_write_json(path or _state_path(), state)


def record_note_task(
    state: dict[str, Any],
    *,
    task_id: str,
    archived_name: str,
) -> None:
    """登记 任务id → 归档文件名，供 task.completed 事件回填结果。"""
    notes = state.setdefault("notes", {})
    notes[str(task_id)] = {"archived": archived_name}


def pop_note_for_task(state: dict[str, Any], task_id: str) -> Optional[str]:
    """取出并移除任务对应的归档文件名；不存在返回 None。"""
    notes = state.get("notes")
    if not isinstance(notes, dict):
        return None
    entry = notes.pop(str(task_id), None)
    if isinstance(entry, dict):
        name = str(entry.get("archived") or "")
        return name or None
    return None

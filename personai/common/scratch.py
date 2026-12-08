"""Session-scoped temporary scratch directories and TTL cleanup.

Modeled on DeepSeek Harness (`@deepseek-ai/dsh-spill-local`):
- Lives under the OS temp directory (`<temp>/personai-scratch/session-<sha256[:16]>`),
  completely outside both the user's git workspace and PersonAI's protected `.personai` data dir.
- Symlink / Windows reparse-point safe: never follows or unlinks symlinks during creation or cleanup.
- Automatically pruned on startup (default retention: 7 days) and when a session is deleted.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import Optional

from personai.common.log import get_logger

_log = get_logger("common.scratch")

DEFAULT_SCRATCH_RETENTION_DAYS = 7
_SESSION_PREFIX = "session-"


def _is_symlink_or_reparse(info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def scratch_root() -> Path:
    """Base directory for all session scratch folders."""
    env = os.environ.get("PERSONAI_SCRATCH_DIR", "").strip()
    if env:
        return Path(env)
    return Path(tempfile.gettempdir()) / "personai-scratch"


def _session_folder_name(session_id: str) -> str:
    digest = hashlib.sha256(str(session_id or "").encode("utf-8")).hexdigest()[:16]
    return f"{_SESSION_PREFIX}{digest}"


def session_scratch_dir(session_id: str, *, root: Optional[Path] = None) -> Path:
    """Deterministic path for ``session_id`` without touching disk."""
    if not str(session_id or "").strip():
        raise ValueError("session_id must not be empty")
    base = root if root is not None else scratch_root()
    return base / _session_folder_name(session_id)


def ensure_session_scratch_dir(session_id: str, *, root: Optional[Path] = None) -> Optional[Path]:
    """Create and validate the private scratch directory for ``session_id``."""
    if not str(session_id or "").strip():
        return None
    base = root if root is not None else scratch_root()
    try:
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        base_info = base.lstat()
        if not stat.S_ISDIR(base_info.st_mode) or _is_symlink_or_reparse(base_info):
            _log.warning("scratch 根目录不是普通文件夹，拒绝使用: %s", base)
            return None

        target = base / _session_folder_name(session_id)
        target.mkdir(exist_ok=True, mode=0o700)
        target_info = target.lstat()
        if not stat.S_ISDIR(target_info.st_mode) or _is_symlink_or_reparse(target_info):
            _log.warning("会话 scratch 目录异常（疑似链接），拒绝使用: %s", target)
            return None
        return target.resolve()
    except OSError as exc:
        _log.warning("创建会话 scratch 目录失败: %s", exc)
        return None


def remove_session_scratch_dir(session_id: str, *, root: Optional[Path] = None) -> bool:
    """Best-effort removal of a single session's scratch folder when the session is deleted."""
    if not str(session_id or "").strip():
        return False
    base = root if root is not None else scratch_root()
    target = base / _session_folder_name(session_id)
    try:
        info = target.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode) or _is_symlink_or_reparse(info):
        return False
    try:
        shutil.rmtree(target, ignore_errors=True)
        return True
    except OSError:
        return False


def prune_scratch_dirs(
    *,
    keep_days: int = DEFAULT_SCRATCH_RETENTION_DAYS,
    root: Optional[Path] = None,
    now: Optional[float] = None,
) -> int:
    """Delete expired files and empty session folders older than ``keep_days``.

    ``keep_days <= 0`` disables automatic cleanup. Returns number of files removed.
    """
    if int(keep_days) <= 0:
        return 0
    base = root if root is not None else scratch_root()
    try:
        base_info = base.lstat()
    except FileNotFoundError:
        return 0
    except OSError:
        return 0
    if not stat.S_ISDIR(base_info.st_mode) or _is_symlink_or_reparse(base_info):
        return 0

    cutoff = (time.time() if now is None else float(now)) - int(keep_days) * 86400
    removed_files = 0

    def _prune_tree(folder: Path) -> bool:
        """Return True if ``folder`` is now completely empty and safe to rmdir."""
        nonlocal removed_files
        empty = True
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return False
        for entry in entries:
            entry_path = Path(entry.path)
            try:
                st_info = entry_path.lstat()
            except OSError:
                empty = False
                continue
            if _is_symlink_or_reparse(st_info):
                # Never follow or delete symlinks / junctions.
                empty = False
                continue
            if stat.S_ISDIR(st_info.st_mode):
                if _prune_tree(entry_path) and st_info.st_mtime < cutoff:
                    try:
                        entry_path.rmdir()
                    except OSError:
                        empty = False
                else:
                    empty = False
            elif stat.S_ISREG(st_info.st_mode):
                if st_info.st_mtime < cutoff:
                    try:
                        entry_path.unlink()
                        removed_files += 1
                    except OSError:
                        empty = False
                else:
                    empty = False
            else:
                empty = False
        return empty

    try:
        top_entries = list(os.scandir(base))
    except OSError:
        return removed_files

    for entry in top_entries:
        if not entry.name.startswith(_SESSION_PREFIX):
            continue
        session_dir = Path(entry.path)
        try:
            info = session_dir.lstat()
        except OSError:
            continue
        if not stat.S_ISDIR(info.st_mode) or _is_symlink_or_reparse(info):
            continue
        is_empty = _prune_tree(session_dir)
        if is_empty and info.st_mtime < cutoff:
            try:
                session_dir.rmdir()
            except OSError:
                pass
    return removed_files


def build_scratch_prompt_section(session_id: str, *, root: Optional[Path] = None) -> str:
    """System-prompt clause instructing the agent to keep temporary files out of the workspace."""
    if not str(session_id or "").strip():
        return ""
    folder = ensure_session_scratch_dir(session_id, root=root)
    if folder is None:
        return ""
    return (
        "## 临时文件与工作区整洁规范\n"
        f"- 当前会话专属临时草稿目录（Scratch）：`{folder}`\n"
        "- 一次性验证脚本、探针代码、临时日志或中间数据文件**必须写入上述草稿目录**，"
        "严禁直接散落在用户项目工作区中（草稿目录内的文件不会混入正式交付物列表，且系统会自动过期清理）。\n"
        "- 只有用户需要保留的正式源码、配置文件、文档与正式单元测试才写入项目工作区；"
        "若因工具或相对路径要求必须在项目内创建临时辅助文件，必须在同一轮结束前主动删除干净。"
    )

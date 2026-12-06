"""Portable archive checks and consistent individual SQLite snapshots."""
from __future__ import annotations

import hashlib
from contextlib import closing
from pathlib import Path, PurePosixPath
import sqlite3
import stat
import time

MANIFEST = 'personai-backup.json'
MAX_UPLOAD = 256 * 1024 * 1024
MAX_EXPANDED = 1024 * 1024 * 1024
MAX_FILES = 10000
EXCLUDED_DIRS = {'_restore', 'backups', '__pycache__'}
EXCLUDED_FILES = {'instance.lock', 'agent-api-token', 'remote-pet-secrets.json', MANIFEST}


def safe_name(name: str) -> str:
    path = PurePosixPath(name)
    if (not name or '\\' in name or ':' in name or name.startswith('/')
            or any(part in {'', '.', '..'} for part in name.rstrip('/').split('/'))
            or any(part.endswith((' ', '.')) for part in path.parts)
            or any(ord(c) < 32 for c in name)):
        raise ValueError('备份包含无效路径')
    reserved = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}
    if any(part.split('.')[0].upper() in reserved for part in path.parts):
        raise ValueError('备份包含系统保留文件名')
    return path.as_posix()


def excluded(name: str) -> bool:
    parts = PurePosixPath(name).parts
    return (any(p.lower() in EXCLUDED_DIRS for p in parts)
            or name.lower() in EXCLUDED_FILES or name.lower().endswith(('.tmp', '-shm')))


def regular_entry(info) -> bool:
    mode = stat.S_IFMT(info.external_attr >> 16)
    return mode in (0, stat.S_IFREG, stat.S_IFDIR)


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def sqlite_snapshot(source: Path, target: Path) -> None:
    deadline = time.monotonic() + 30
    def progress(_status, _remaining, _total):
        if time.monotonic() >= deadline:
            raise TimeoutError('数据库备份超时，请稍后重试')
    with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)) as src:
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst, pages=256, progress=progress, sleep=.01)


def checked_target(root: Path, name: str) -> Path:
    name = safe_name(name)
    target = root.joinpath(*PurePosixPath(name).parts)
    resolved_root = root.resolve()
    if not target.resolve().is_relative_to(resolved_root):
        raise ValueError('恢复路径超出数据目录')
    for item in (target, *target.parents):
        if item == root:
            break
        if item.is_symlink() or (hasattr(item, 'is_junction') and item.is_junction()):
            raise ValueError('恢复目标不能是链接或联接目录')
    return target

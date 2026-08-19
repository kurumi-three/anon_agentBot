"""数据目录管理：统计、导出备份、清空运行时数据。

所有用户数据在 `.personai/`（或 PERSONAI_DATA_DIR）。本模块只做纯文件操作，
UI 在 data_page.py。绝不自动删除 packs / API 密钥，除非调用方显式要求。
"""
from __future__ import annotations

import os
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from .config import ensure_personai_dir, get_personai_dir
from .log import get_logger

_log = get_logger("data_manager")

# 备份时可跳过的大型/可再生目录（默认跳过，减小 zip）
DEFAULT_EXPORT_SKIP = frozenset(
    {
        "logs",
        "tts-cache",
        "speech-models",
        "live2d-models",
        "__pycache__",
    }
)

# 默认清空时保留：配置、密钥、领域包、本地下载的大模型
DEFAULT_CLEAR_KEEP = frozenset(
    {
        "packs",
        "model-providers.json",
        "provider-secrets.json",
        "app-config.json",
        "mode-state.json",
        "sidecar-config.json",
        "speech-models",
        "live2d-models",
    }
)


def data_dir_path() -> Path:
    return get_personai_dir()


def _dir_size_bytes(root: Path) -> int:
    total = 0
    if not root.exists():
        return 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                continue
    return total


def _count_entries(root: Path) -> tuple[int, int]:
    """返回 (文件数, 直接子项数)。"""
    files = 0
    children = 0
    if not root.exists():
        return 0, 0
    try:
        children = sum(1 for _ in root.iterdir())
    except OSError:
        children = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        files += len(filenames)
    return files, children


def format_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 * 1024 * 1024):.2f} GB"


def data_dir_stats() -> dict[str, Any]:
    """数据目录概况，供 UI 展示。"""
    root = ensure_personai_dir()
    size = _dir_size_bytes(root)
    files, children = _count_entries(root)
    entries: list[dict[str, Any]] = []
    try:
        for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if child.is_dir():
                sz = _dir_size_bytes(child)
                kind = "dir"
            else:
                try:
                    sz = child.stat().st_size
                except OSError:
                    sz = 0
                kind = "file"
            entries.append(
                {
                    "name": child.name,
                    "kind": kind,
                    "size": sz,
                    "size_label": format_bytes(sz),
                }
            )
    except OSError as e:
        _log.warning(f"列举数据目录失败: {e}")

    return {
        "path": str(root.resolve()),
        "exists": root.is_dir(),
        "size": size,
        "size_label": format_bytes(size),
        "file_count": files,
        "child_count": children,
        "entries": entries,
    }


def open_data_dir() -> Path:
    """确保目录存在并返回路径；打开资源管理器由 UI 调 QDesktopServices。"""
    return ensure_personai_dir()


def _iter_export_files(
    root: Path,
    *,
    skip_names: frozenset[str],
) -> Iterable[Path]:
    skip_top = {n.lower() for n in skip_names}
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        # 顶层目录名在 skip 列表则整枝剪掉
        if rel_dir.parts and rel_dir.parts[0].lower() in skip_top:
            dirnames[:] = []
            continue
        # 任意层级的 __pycache__ 等
        dirnames[:] = [d for d in dirnames if d.lower() not in skip_top]
        for name in filenames:
            if name.lower().endswith(".tmp"):
                continue
            yield Path(dirpath) / name


def export_backup(
    dest_zip: Path | str,
    *,
    include_local_models: bool = False,
    include_logs: bool = False,
    include_tts_cache: bool = False,
) -> Path:
    """把 .personai 打成 zip。默认跳过 speech/live2d 模型、logs、tts-cache。

    返回写出的 zip 路径。
    """
    root = ensure_personai_dir()
    dest = Path(dest_zip)
    if dest.suffix.lower() != ".zip":
        dest = dest.with_suffix(".zip")
    dest.parent.mkdir(parents=True, exist_ok=True)

    skip = set(DEFAULT_EXPORT_SKIP)
    if include_local_models:
        skip.discard("speech-models")
        skip.discard("live2d-models")
    if include_logs:
        skip.discard("logs")
    if include_tts_cache:
        skip.discard("tts-cache")
    skip_frozen = frozenset(skip)

    # 写到临时再替换，避免导出失败留下半截 zip
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for file_path in _iter_export_files(root, skip_names=skip_frozen):
                arc = file_path.relative_to(root).as_posix()
                zf.write(file_path, arcname=arc)
        if dest.exists():
            dest.unlink()
        tmp.replace(dest)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise

    _log.info(f"已导出备份 → {dest}")
    return dest


def default_backup_filename() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"personai-backup-{stamp}.zip"


def clear_runtime_data(
    *,
    keep: Optional[Iterable[str]] = None,
) -> dict[str, Any]:
    """删除数据目录下除 keep 名单外的顶层项。

    默认保留 packs、model-providers、app/mode/sidecar 配置、speech/live2d 模型。
    返回 {deleted: [...], kept: [...], errors: [...]}。
    """
    root = ensure_personai_dir()
    keep_set = {n.lower() for n in (keep if keep is not None else DEFAULT_CLEAR_KEEP)}

    deleted: list[str] = []
    kept: list[str] = []
    errors: list[str] = []

    try:
        children = list(root.iterdir())
    except OSError as e:
        return {"deleted": [], "kept": [], "errors": [str(e)]}

    for child in children:
        name = child.name
        if name.lower() in keep_set:
            kept.append(name)
            continue
        try:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
            deleted.append(name)
        except OSError as e:
            errors.append(f"{name}: {e}")
            _log.warning(f"删除 {child} 失败: {e}")

    _log.info(f"清空运行时数据: deleted={deleted} kept={kept} errors={errors}")
    return {"deleted": deleted, "kept": kept, "errors": errors}

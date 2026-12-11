"""Bounded, sandbox-respecting workspace file listing for composer `@` mentions."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from personai.security.paths import (
    EXCLUDED_DIRECTORIES,
    inside_app_data,
    sensitive_path,
    unsafe_local_path,
)
from personai.tools.tool_config import validate_workspace_root

MAX_SCAN_ENTRIES = 1600
MAX_DEPTH = 5


def list_workspace_files(
    root: str | Path,
    query: str = "",
    *,
    limit: int = 30,
) -> dict[str, Any]:
    """Return safe relative file paths under ``root`` matching ``query``."""
    resolved, error = validate_workspace_root(str(root or ""))
    if resolved is None:
        return {"ok": False, "error": error or "工作区路径不可用", "files": []}

    cap = max(1, min(int(limit or 30), 80))
    needle = str(query or "").strip().lower().replace("\\", "/")
    scanned = 0
    truncated = False
    matches: list[tuple[int, str, str]] = []

    root_str = str(resolved)
    root_depth = len(resolved.parts)

    for dirpath, dirnames, filenames in os.walk(root_str, topdown=True, followlinks=False):
        current = Path(dirpath)
        depth = len(current.parts) - root_depth
        kept_dirs: list[str] = []
        if depth < MAX_DEPTH:
            for dname in sorted(dirnames):
                lower = dname.casefold()
                if lower in EXCLUDED_DIRECTORIES or dname.startswith("."):
                    continue
                candidate = current / dname
                if candidate.is_symlink() or unsafe_local_path(candidate) or sensitive_path(candidate) or inside_app_data(candidate):
                    continue
                kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            scanned += 1
            if scanned > MAX_SCAN_ENTRIES:
                truncated = True
                break
            if fname.startswith(".env"):
                continue
            full = current / fname
            if full.is_symlink() or unsafe_local_path(full) or sensitive_path(full) or inside_app_data(full):
                continue
            try:
                rel = full.relative_to(resolved).as_posix()
            except ValueError:
                continue
            if needle:
                rel_lower = rel.lower()
                name_lower = fname.lower()
                if needle not in rel_lower:
                    continue
                rank = 0 if name_lower.startswith(needle) else 1 if needle in name_lower else 2
            else:
                rank = 0
            matches.append((rank, rel, fname))
        if truncated:
            break

    matches.sort(key=lambda item: (item[0], len(item[1]), item[1]))
    files = [{"path": rel, "name": name} for _, rel, name in matches[:cap]]
    return {"ok": True, "root": root_str, "files": files, "truncated": truncated}

"""Filesystem storage reads shared by diary generation and activity queries."""
from pathlib import Path
from typing import Any

from personai.config import get_personai_dir

DIARY_DIR_NAME = "diary"


def diary_dir() -> Path:
    d = get_personai_dir() / DIARY_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d



def list_diaries(limit: int = 30, *, strict: bool = False) -> list[dict[str, Any]]:
    """最近的日记列表（新到旧）。"""
    try:
        files = sorted(diary_dir().glob("*.md"), reverse=True)
    except OSError:
        if strict:
            raise
        return []
    out: list[dict[str, Any]] = []
    for path in files[: max(1, limit)]:
        try:
            text = path.read_text("utf-8", errors="replace")
        except OSError:
            if strict:
                raise
            continue
        out.append({"day": path.stem, "path": str(path), "content": text})
    return out

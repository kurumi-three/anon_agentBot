"""Write code-context.json snapshot from accumulated changes."""

import json
import os
import time
from pathlib import Path
from personai.perception.code_watcher.watcher import ChangeRecord
from personai.perception.code_watcher.config import get_personai_dir


def _output_path() -> Path:
    return get_personai_dir() / "code-context.json"


def write_snapshot(
    changes: list[ChangeRecord],
    config: dict,
    active_file: str | None = None,
    project_name: str | None = None,
) -> None:
    """Deduplicate, sort, cap, and write the snapshot JSON.

    project_name: 活跃项目名（多项目工作区切换时由调用方传入）；
    缺省回退到 cwd 目录名，保持旧行为。
    """
    max_files = config.get("max_files", 20)

    # Sort by last_modified descending (most recent first)
    changes.sort(key=lambda c: c.last_modified, reverse=True)

    # Deduplicate by path (keep most recent)
    seen: set[str] = set()
    unique: list[ChangeRecord] = []
    for c in changes:
        if c.rel_path not in seen:
            seen.add(c.rel_path)
            unique.append(c)

    # Cap
    unique = unique[:max_files]

    # Project name: caller-provided active workspace, else cwd dir name
    project_name = project_name or Path(os.getcwd()).name

    snapshot = {
        "changedFiles": [c.to_dict() for c in unique],
        "activeFile": active_file,
        "projectName": project_name,
        "capturedAt": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
    }

    # Ensure output directory exists
    output_path = _output_path()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), "utf-8")

"""Runtime diagnostics for watcher status pages."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from personai.perception.code_watcher.config import get_code_watcher_config
from personai.perception.vision_watcher.config import load_config as load_sidecar_config

from personai.config import get_personai_dir
from personai.workspace import workspaces


def _read_json(path: Path) -> tuple[Any, str | None]:
    try:
        return json.loads(path.read_text("utf-8")), None
    except FileNotFoundError:
        return None, "missing"
    except json.JSONDecodeError as e:
        return None, f"invalid JSON: {e}"
    except OSError as e:
        return None, str(e)


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _age_seconds(value: Any) -> int | None:
    parsed = _parse_timestamp(value)
    if parsed is None:
        return None
    return max(0, int((datetime.now(timezone.utc) - parsed).total_seconds()))


def _context_status(path: Path) -> dict[str, Any]:
    data, error = _read_json(path)
    status: dict[str, Any] = {
        "path": str(path),
        "exists": error != "missing",
        "error": None if error == "missing" else error,
        "captured_at": None,
        "age_seconds": None,
    }
    if not isinstance(data, dict):
        return status
    captured_at = data.get("capturedAt")
    status["captured_at"] = captured_at if isinstance(captured_at, str) else None
    status["age_seconds"] = _age_seconds(captured_at)
    status["data"] = data
    return status


def _runtime_section_status(runtime_data: Any, runtime_error: str | None, section: str) -> dict[str, Any]:
    data = runtime_data.get(section) if isinstance(runtime_data, dict) else None
    data = data if isinstance(data, dict) else {}
    updated_at = data.get("updatedAt")
    last_error_at = data.get("lastErrorAt")
    status = {
        **data,
        "exists": runtime_error != "missing",
        "error": None if runtime_error == "missing" else runtime_error,
        "updated_at": updated_at if isinstance(updated_at, str) else None,
        "age_seconds": _age_seconds(updated_at),
        "last_error_at": last_error_at if isinstance(last_error_at, str) else None,
        "last_error_age_seconds": _age_seconds(last_error_at),
    }
    return status


def _active_workspace_status() -> dict[str, Any]:
    active = workspaces.get_active()
    if not active:
        return {
            "configured": False,
            "name": None,
            "path": None,
            "exists": False,
            "watch_dir": None,
        }
    path = active.get("path")
    exists = bool(path and Path(path).is_dir())
    return {
        "configured": True,
        "name": active.get("name") or active.get("id"),
        "path": path,
        "exists": exists,
        "watch_dir": workspaces.active_watch_dir(),
    }


def load_runtime_diagnostics() -> dict[str, Any]:
    """Read current watcher-related runtime state from config and context files."""
    data_dir = get_personai_dir()
    active = _active_workspace_status()

    code_config_error = None
    try:
        code_config = get_code_watcher_config()
    except Exception as e:  # noqa: BLE001
        code_config = {}
        code_config_error = str(e)

    vision_config_error = None
    try:
        vision_config = load_sidecar_config().get("vision_watcher", {})
    except Exception as e:  # noqa: BLE001
        vision_config = {}
        vision_config_error = str(e)

    configured_watch_dirs = code_config.get("watch_dirs") if isinstance(code_config, dict) else []
    if not isinstance(configured_watch_dirs, list):
        configured_watch_dirs = []
    if active["watch_dir"]:
        effective_watch_dirs = [active["watch_dir"]]
    elif configured_watch_dirs:
        effective_watch_dirs = [str(p) for p in configured_watch_dirs]
    else:
        effective_watch_dirs = [str(Path(os.getcwd()))]

    code_context = _context_status(data_dir / "code-context.json")
    code_data = code_context.get("data") if isinstance(code_context.get("data"), dict) else {}
    changed_files = code_data.get("changedFiles") if isinstance(code_data, dict) else []
    if not isinstance(changed_files, list):
        changed_files = []

    vision_context = _context_status(data_dir / "vision-context.json")
    vision_data = vision_context.get("data") if isinstance(vision_context.get("data"), dict) else {}

    runtime_data, runtime_error = _read_json(data_dir / "runtime-status.json")

    return {
        "data_dir": str(data_dir),
        "active_workspace": active,
        "code_watcher": {
            "enabled": bool(code_config.get("enabled", True)) if isinstance(code_config, dict) else False,
            "config_error": code_config_error,
            "configured_watch_dirs": configured_watch_dirs,
            "effective_watch_dirs": effective_watch_dirs,
            "context": {
                **{k: v for k, v in code_context.items() if k != "data"},
                "project_name": code_data.get("projectName") if isinstance(code_data, dict) else None,
                "active_file": code_data.get("activeFile") if isinstance(code_data, dict) else None,
                "changed_files_count": len(changed_files),
            },
            "runtime": _runtime_section_status(runtime_data, runtime_error, "code_watcher"),
        },
        "vision_watcher": {
            "enabled": bool(vision_config.get("enabled", False)) if isinstance(vision_config, dict) else False,
            "config_error": vision_config_error,
            "interval_seconds": vision_config.get("interval_seconds") if isinstance(vision_config, dict) else None,
            "vision_provider_id": vision_config.get("vision_provider_id") if isinstance(vision_config, dict) else None,
            "context": {
                **{k: v for k, v in vision_context.items() if k != "data"},
                "summary": vision_data.get("summary") if isinstance(vision_data, dict) else None,
                "confidence": vision_data.get("confidence") if isinstance(vision_data, dict) else None,
            },
            "runtime": _runtime_section_status(runtime_data, runtime_error, "vision_watcher"),
        },
    }

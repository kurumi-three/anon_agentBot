"""Shared runtime status file helpers."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import Any

from .config import get_personai_dir

_lock = threading.Lock()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _status_path():
    return get_personai_dir() / "runtime-status.json"


def load_runtime_status() -> dict[str, Any]:
    """Read runtime-status.json. Bad or missing files return an empty dict."""
    try:
        data = json.loads(_status_path().read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def update_runtime_status(section: str, values: dict[str, Any]) -> None:
    """Merge a section into runtime-status.json and stamp updatedAt."""
    with _lock:
        status = load_runtime_status()
        current = status.get(section)
        merged = dict(current) if isinstance(current, dict) else {}
        if values.get("lastError"):
            values = {**values, "lastErrorAt": now_iso()}
        merged.update(values)
        merged["updatedAt"] = now_iso()
        status[section] = merged

        path = _status_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(status, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(path)

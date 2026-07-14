"""Persist UI-only state for the desktop-pet room."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from .config import atomic_write_json, get_personai_dir

Position = list[float]


def _store_path() -> Path:
    return get_personai_dir() / "task-canvas.json"


def _load_store() -> dict:
    try:
        data = json.loads(_store_path().read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_store(data: dict) -> None:
    atomic_write_json(_store_path(), data)


def _coerce_pos(value) -> Optional[Position]:
    if (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(isinstance(item, (int, float)) for item in value)
    ):
        return [float(value[0]), float(value[1])]
    return None


def load_positions() -> dict[str, Position]:
    raw = _load_store().get("positions")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Position] = {}
    for node_id, pos in raw.items():
        if not isinstance(node_id, str):
            continue
        clean = _coerce_pos(pos)
        if clean is not None:
            out[node_id] = clean
    return out


def save_positions(positions: dict[str, Position]) -> None:
    data = _load_store()
    data["positions"] = positions
    _save_store(data)


def set_node_position(node_id: str, x: float, y: float) -> dict[str, Position]:
    if not node_id:
        return load_positions()
    positions = load_positions()
    positions[str(node_id)] = [float(x), float(y)]
    save_positions(positions)
    return positions


def remove_node_position(node_id: str) -> dict[str, Position]:
    if not node_id:
        return load_positions()
    positions = load_positions()
    positions.pop(str(node_id), None)
    save_positions(positions)
    return positions

"""Pure storage helpers for model and vision settings."""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from typing import Any

from .config import ensure_personai_dir


@dataclass
class ProviderSettings:
    providers: list[dict[str, Any]]
    selected_provider_id: str | None
    work_provider_id: str | None
    companion_provider_id: str | None
    app_config: dict[str, Any]
    mode_state: dict[str, Any]


VISION_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 30,
    "min_change_threshold": 0.05,
    "vision_provider_id": None,
}


def _read_json(name: str, default):
    path = ensure_personai_dir() / name
    try:
        return json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _write_json(name: str, data) -> None:
    """原子性写入（先写临时文件再替换），防止写一半崩溃留下损坏的 JSON。"""
    path = ensure_personai_dir() / name
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def normalize_base_url(url: str) -> str:
    value = url.strip().rstrip("/")
    if not value:
        return ""
    if value.endswith("/v1"):
        return value
    return f"{value}/v1"


def new_provider_id() -> str:
    stamp = int(time.time() * 1000)
    suffix = "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(5))
    return f"p_{stamp:x}_{suffix}"


def load_provider_settings() -> ProviderSettings:
    providers = _read_json("model-providers.json", [])
    if not isinstance(providers, list):
        providers = []

    app_config = _read_json("app-config.json", {})
    if not isinstance(app_config, dict):
        app_config = {}

    mode_state = _read_json("mode-state.json", {})
    if not isinstance(mode_state, dict):
        mode_state = {}

    return ProviderSettings(
        providers=[p for p in providers if isinstance(p, dict)],
        selected_provider_id=app_config.get("selectedProviderId"),
        work_provider_id=mode_state.get("workProviderId"),
        companion_provider_id=mode_state.get("companionProviderId"),
        app_config=app_config,
        mode_state=mode_state,
    )


def save_provider_settings(settings: ProviderSettings) -> None:
    valid_ids = {p.get("id") for p in settings.providers}

    def set_or_remove(target: dict[str, Any], key: str, value: str | None) -> None:
        if value and value in valid_ids:
            target[key] = value
        else:
            target.pop(key, None)

    set_or_remove(settings.app_config, "selectedProviderId", settings.selected_provider_id)
    set_or_remove(settings.mode_state, "workProviderId", settings.work_provider_id)
    set_or_remove(settings.mode_state, "companionProviderId", settings.companion_provider_id)

    _write_json("model-providers.json", settings.providers)
    _write_json("app-config.json", settings.app_config)
    _write_json("mode-state.json", settings.mode_state)


def save_app_config(app_config: dict[str, Any]) -> None:
    _write_json("app-config.json", app_config)


def load_vision_settings() -> dict[str, Any]:
    """读 sidecar-config.json 的 vision_watcher 段，缺省补全默认值。"""
    cfg = _read_json("sidecar-config.json", {})
    vision = cfg.get("vision_watcher") if isinstance(cfg, dict) else None
    merged = dict(VISION_DEFAULTS)
    if isinstance(vision, dict):
        merged.update(vision)
    return merged


def save_vision_settings(vision: dict[str, Any]) -> None:
    """只更新 vision_watcher 段，保留 sidecar-config.json 中其他模块的配置。"""
    cfg = _read_json("sidecar-config.json", {})
    if not isinstance(cfg, dict):
        cfg = {}
    existing = cfg.get("vision_watcher")
    merged = existing if isinstance(existing, dict) else {}
    merged.update(vision)
    cfg["vision_watcher"] = merged
    _write_json("sidecar-config.json", cfg)

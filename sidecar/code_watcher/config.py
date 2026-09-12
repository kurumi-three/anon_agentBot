"""Code watcher configuration."""

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any


DEFAULT_CONFIG: dict[str, Any] = {
    "code_watcher": {
        "enabled": True,
        "watch_dirs": [],
        "ignore_patterns": [
            "node_modules",
            "venv",
            ".venv",
            ".git",
            "dist",
            ".next",
            ".personai",
            "__pycache__",
            ".claude",
            ".idea",  # PyCharm 自己不停写 workspace.xml,不是代码变更
            ".vscode",
            "study",  # 学习资料,批量转换会刷出成百上千个文件事件
        ],
        "snapshot_interval_ms": 5000,
        "max_files": 20,
        "max_diff_lines": 50,
    }
}


def get_personai_dir() -> Path:
    data_dir = os.environ.get("PERSONAI_DATA_DIR")
    if data_dir:
        return Path(data_dir)
    return Path(os.getcwd()) / ".personai"


def get_config_path() -> Path:
    return get_personai_dir() / "sidecar-config.json"


def load_config() -> dict[str, Any]:
    """Load sidecar config, falling back to defaults."""
    config = deepcopy(DEFAULT_CONFIG)
    try:
        raw = get_config_path().read_text("utf-8")
        parsed = json.loads(raw)
        # Merge: user config overrides defaults
        for key in parsed:
            if key in config and isinstance(config[key], dict) and isinstance(parsed[key], dict):
                config[key].update(parsed[key])
            else:
                config[key] = parsed[key]
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return config


def get_code_watcher_config() -> dict[str, Any]:
    """Get code_watcher specific config."""
    return load_config().get("code_watcher", DEFAULT_CONFIG["code_watcher"])

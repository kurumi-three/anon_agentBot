"""配置加载模块

从 .personai/sidecar-config.json 读取配置
"""

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any


DEFAULT_CONFIG = {
    "vision_watcher": {
        "enabled": False,  # 默认关闭，需在设置中开启
        "ocr_fallback_enabled": False,
        "interval_seconds": 30,  # 截图间隔（秒）
        "min_change_threshold": 0.05,  # 最小变化阈值（0-1），低于此值跳过分析
        "vision_provider_id": None,  # 指定用于 vision 的 provider ID（如果为 None，使用第一个支持 vision 的）
    }
}


def get_base_dir() -> Path:
    """获取项目根目录的 .personai 路径"""
    data_dir = os.environ.get("PERSONAI_DATA_DIR")
    if data_dir:
        return Path(data_dir)

    # 从 personai/perception/vision_watcher 定位源码根；保留既有数据目录
    current = Path(__file__).resolve()
    project_root = current.parents[3]
    return project_root / ".personai"


def load_config() -> dict[str, Any]:
    """加载 sidecar 配置"""
    config_path = get_base_dir() / "sidecar-config.json"

    if not config_path.exists():
        return deepcopy(DEFAULT_CONFIG)

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            user_config = json.load(f)

        # 合并默认配置和用户配置
        config = deepcopy(DEFAULT_CONFIG)
        if (
            isinstance(user_config, dict)
            and isinstance(user_config.get("vision_watcher"), dict)
        ):
            config["vision_watcher"].update(user_config["vision_watcher"])

        return config
    except Exception as e:
        print(f"[Config] 加载配置失败: {e}，使用默认配置")
        return DEFAULT_CONFIG


def save_config(config: dict[str, Any]) -> None:
    """保存配置，保留 sidecar-config.json 中其他模块的配置。"""
    config_path = get_base_dir() / "sidecar-config.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)

    merged: dict[str, Any] = {}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            existing = json.load(f)
        if isinstance(existing, dict):
            merged.update(existing)
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    for key, value in config.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key].update(value)
        else:
            merged[key] = value

    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False)

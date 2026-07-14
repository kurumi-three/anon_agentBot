"""配置与路径。

.personai/ 存所有运行时数据(模型配置、上下文快照、对话、记忆),
与 Electron 版同构——同一份目录两边都能读,迁移无成本。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def get_app_root() -> Path:
    """项目根(打包后是可执行文件所在目录,开发时是源码根)。"""
    return Path(__file__).resolve().parent.parent


def get_personai_dir() -> Path:
    """.personai 数据目录。优先用环境变量(打包后由入口注入 userData 路径)。"""
    env = os.environ.get("PERSONAI_DATA_DIR")
    if env:
        return Path(env)
    return get_app_root() / ".personai"


def ensure_personai_dir() -> Path:
    d = get_personai_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def atomic_write_json(
    path: Path | str,
    data: Any,
    *,
    indent: int = 2,
    ensure_ascii: bool = False,
    trailing_newline: bool = False,
) -> None:
    """原子性写 JSON：先写同目录临时文件再 replace，防止写一半崩溃留下坏文件。

    临时文件名为 `<stem><suffix>.tmp`（如 `foo.json` → `foo.json.tmp`）。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent)
    if trailing_newline:
        text += "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, "utf-8")
    tmp.replace(path)


def load_app_config() -> dict:
    """读 app-config.json;缺失/损坏返回空 dict,绝不抛。"""
    cfg_path = get_personai_dir() / "app-config.json"
    try:
        cfg = json.loads(cfg_path.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def get_companion_live2d_path() -> str | None:
    """主桌宠的 Live2D 模型路径（app-config.json 的 companionLive2D）。

    返回经校验、确实存在的 .model3.json 绝对路径；未配置 / 文件不存在 / 后缀不对 /
    JSON 坏掉，一律返回 None —— 上层据此回退到 Doro 立绘。
    """
    value = load_app_config().get("companionLive2D")
    if not isinstance(value, str) or not value.strip():
        return None
    p = Path(value)
    if not (p.suffix.lower() == ".json" and p.name.lower().endswith(".model3.json") and p.is_file()):
        return None
    try:
        model_config = json.loads(p.read_text("utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(model_config, dict):
        return None
    return str(p)

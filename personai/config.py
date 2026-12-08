"""配置与路径。

.personai/ 存所有运行时数据(模型配置、上下文快照、对话、记忆),
与 Electron 版同构——同一份目录两边都能读,迁移无成本。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from personai.common.storage import atomic_write_json, json_transaction, update_json

# 用 stdlib logger 而非 .log:config 是最底层模块,不能反向依赖日志模块
_log = logging.getLogger("personai.config")
_SOURCE_ROOT = Path(__file__).resolve().parent.parent


def get_app_root() -> Path:
    """只读资源根：源码根或 PyInstaller 解包目录。"""
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(bundle_root)
    return _SOURCE_ROOT


def get_personai_dir() -> Path:
    """.personai 数据目录。环境变量最高优先；打包版支持安装/便携两种。"""
    env = os.environ.get("PERSONAI_DATA_DIR")
    if env:
        return Path(env)
    if getattr(sys, "frozen", False):
        executable_dir = Path(sys.executable).resolve().parent
        if (executable_dir / "portable.flag").is_file():
            return executable_dir / ".personai"
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / "PersonAI"
        return Path.home() / "AppData" / "Local" / "PersonAI"
    return get_app_root() / ".personai"


def ensure_personai_dir() -> Path:
    d = get_personai_dir()
    d.mkdir(parents=True, exist_ok=True)
    if getattr(sys, "frozen", False):
        _seed_default_packs(d)
    return d


def _seed_default_packs(data_dir: Path) -> None:
    """Copy bundled starter packs once without overwriting user changes."""

    source = get_app_root() / ".personai" / "packs"
    target = data_dir / "packs"
    try:
        if source.resolve() == target.resolve() or not source.is_dir():
            return
        target.mkdir(parents=True, exist_ok=True)
        for pack in source.iterdir():
            destination = target / pack.name
            if destination.exists():
                continue
            if pack.is_dir():
                shutil.copytree(pack, destination)
            elif pack.is_file():
                shutil.copy2(pack, destination)
    except OSError as exc:
        _log.warning("播种默认 Pack 失败: %s", exc)


def quarantine_corrupt_file(path: Path | str, reason: str = "") -> Path | None:
    """把损坏的数据文件改名保留现场,返回隔离后的路径(失败返回 None)。

    改名为 `<原名>.corrupt-<UTC时间戳>`。损坏文件留在原位的话,每次读取都
    静默清零、下次保存才覆盖——用户既不知道数据坏了,也没机会救回来。
    挪走后:读取按「文件不存在」走默认值,现场留给人工恢复。
    改名失败(文件被占用等)不抛,保持旧行为。
    """
    path = Path(path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    try:
        path.replace(target)
    except OSError as e:
        _log.warning("隔离损坏文件失败 %s: %s", path, e)
        return None
    _log.warning("数据文件损坏已隔离: %s → %s (%s)", path.name, target.name, reason)
    return target


def load_json_guarded(path: Path | str, fallback: Any) -> Any:
    """读 JSON:缺失返回 fallback;内容损坏则隔离现场后返回 fallback;绝不抛。

    只有 JSONDecodeError(内容确认坏了)才隔离;读取本身失败(OSError,
    可能是暂时性占用)不动文件,下次再试。
    """
    path = Path(path)
    from personai.common.storage import read_json
    try:
        return read_json(path)
    except (FileNotFoundError, OSError):
        return fallback
    except json.JSONDecodeError:
        # Recheck under the writer lock: a concurrent save may have repaired it.
        with json_transaction(path):
            try:
                return read_json(path, cached=False)
            except (FileNotFoundError, OSError):
                return fallback
            except json.JSONDecodeError as error:
                quarantine_corrupt_file(path, reason=str(error))
                return fallback


def load_app_config() -> dict:
    """读 app-config.json;缺失返回空 dict,损坏隔离现场后返回空 dict,绝不抛。"""
    cfg = load_json_guarded(get_personai_dir() / "app-config.json", {})
    if not isinstance(cfg, dict) or not cfg:
        return {}
    from personai.common.json_schema import migrate_document

    migrated, _report = migrate_document("app-config.json", cfg, stamp_version=False)
    return migrated


def is_companion_live2d_enabled() -> bool:
    """是否启用 Live2D 动态立绘渲染（默认开启；关闭后切回轻量占位外观并释放渲染开销）。"""
    raw = load_app_config().get("companionLive2DEnabled", True)
    return True if raw is None else bool(raw)


def get_companion_live2d_path() -> str | None:
    """主桌宠的 Live2D 模型路径（app-config.json 的 companionLive2D）。

    返回经校验、确实存在的 .model3.json 绝对路径；未配置 / 文件不存在 / 后缀不对 /
    JSON 坏掉，一律返回 None —— 上层据此回退到 无需图片的占位外观。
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

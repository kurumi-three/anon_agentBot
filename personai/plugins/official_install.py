"""Installing, updating and removing official plugin packages (decision 0014).

Packages use a bundled zip when available. An explicit install may download
from this project's versioned GitHub Release when the bundle is absent.
Local zip imports are also supported. Every source must match the catalog's
SHA-256 and file list before installation.

What is installed is recorded in ``plugins/official/state.json`` under the
data directory. A version directory counts only once the state names it, so a
failed or interrupted install or update leaves the previous one in force.

Changes take effect after a restart (first version, 0014 section 4): the
plugin host is sealed once running and modules already imported cannot be
unloaded. Disabling a plugin still stops it at once (its own switch).
"""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import httpx

from personai.common.http_tls import verified_ssl_context
from personai.common.log import get_logger
from personai.common.storage import atomic_write_json, read_json
from personai.config import get_app_root, get_personai_dir
from personai.plugins.official import (
    CatalogEntry,
    OfficialPackageError,
    is_link,
    load_catalog,
    missing_requirement,
    normalized,
)

_log = get_logger("plugins.official_install")

MAX_ZIP_BYTES = 8_000_000
RELEASE_DOWNLOADS = "https://github.com/kurumi-three/anon_agentBot/releases/download"
STATE_FILE = "state.json"
_lock = threading.RLock()


def base_dir() -> Path:
    return get_personai_dir() / "plugins" / "official"


def _state_path() -> Path:
    return base_dir() / STATE_FILE


def read_state() -> dict:
    """{"plugins": {id: {"version", "state"}}, "migrated": [...]}. A missing or
    unreadable file means nothing installed."""
    try:
        raw = read_json(_state_path())
    except FileNotFoundError:
        return {"plugins": {}, "migrated": []}
    except (OSError, ValueError) as exc:
        _log.warning("官方插件安装记录无法读取，按未安装处理（%s）", type(exc).__name__)
        return {"plugins": {}, "migrated": []}
    plugins = raw.get("plugins") if isinstance(raw, dict) else None
    migrated = raw.get("migrated") if isinstance(raw, dict) else None
    return {"plugins": plugins if isinstance(plugins, dict) else {},
            "migrated": [str(v) for v in migrated] if isinstance(migrated, list) else []}


def _write_state(state: dict) -> None:
    base_dir().mkdir(parents=True, exist_ok=True)
    atomic_write_json(_state_path(), state, trailing_newline=True)


def installed_version(plugin_id: str) -> str:
    """The version the state records as installed, or ""."""
    record = read_state()["plugins"].get(plugin_id)
    if isinstance(record, dict) and record.get("state") == "installed":
        return str(record.get("version") or "")
    return ""


def bundled_dir() -> Path:
    """Where the zips that ship with the app are. A packaged build carries
    them in ``packages/official/`` next to the executable (absent in a
    core-only build); a source checkout uses the output of
    ``tools/official_plugins.py --package build/official-plugins``."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "packages" / "official"
    return get_app_root() / "build" / "official-plugins"


def bundled_zip(entry: CatalogEntry) -> Optional[Path]:
    path = bundled_dir() / entry.archive
    return path if path.is_file() else None


def _read_zip(path: Path) -> bytes:
    if is_link(path):
        raise OfficialPackageError("插件包不能是链接")
    size = path.stat().st_size
    if size > MAX_ZIP_BYTES:
        raise OfficialPackageError("插件包过大")
    data = path.read_bytes()
    if len(data) != size:
        raise OfficialPackageError("读取时插件包发生变化")
    return data


def identify(data: bytes, catalog: dict[str, CatalogEntry]) -> CatalogEntry:
    """The catalog entry whose package these bytes are, by whole-zip SHA-256.
    Anything that is not an official package of this app version is refused."""
    digest = hashlib.sha256(data).hexdigest()
    for entry in catalog.values():
        if entry.sha256 == digest:
            return entry
    raise OfficialPackageError("这不是本版本 PersonAI 的官方插件包（校验值与官方目录不符），已拒绝")


def _extract(data: bytes, entry: CatalogEntry, target: Path) -> None:
    """Write the package into ``target`` (which must not exist yet). The zip
    already matched the catalog's SHA-256; its entries must still be exactly
    the catalog's files plus plugin.json, as plain files with safe names."""
    expected = set(entry.files) | {"plugin.json"}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        if len(names) != len(set(names)) or set(names) != expected:
            raise OfficialPackageError("插件包内容与官方目录不符")
        target.mkdir(parents=True)
        for info in infos:
            if info.is_dir() or "\\" in info.filename or info.filename.startswith("/") or ".." in info.filename.split("/"):
                raise OfficialPackageError("插件包含有不安全的路径")
            destination = target / info.filename
            destination.parent.mkdir(parents=True, exist_ok=True)
            content = archive.read(info)
            if info.filename != "plugin.json" and hashlib.sha256(normalized(content)).hexdigest() != entry.files[info.filename]:
                raise OfficialPackageError(f"插件包文件与官方目录不符：{info.filename}")
            destination.write_bytes(content)


def install_bytes(data: bytes, *, expected_id: str = "", should_stop=lambda: False) -> dict:
    """Install (or update to) the official package in ``data``. Returns
    {"id", "version", "restart": True}. On any failure nothing changes: the
    new version is written to a staging directory and becomes current only by
    a final rename and a state update."""
    catalog = load_catalog()
    entry = identify(data, catalog)
    if expected_id and entry.plugin_id != expected_id:
        raise OfficialPackageError("所选插件包不是要安装的插件")
    with _lock:
        if should_stop():
            raise InterruptedError("已取消扩展安装")
        base = base_dir()
        if is_link(base) or (base.exists() and not base.is_dir()):
            raise OfficialPackageError("插件安装目录无效")
        plugin_dir = base / entry.plugin_id
        if is_link(plugin_dir):
            raise OfficialPackageError("插件安装目录含有链接")
        plugin_dir.mkdir(parents=True, exist_ok=True)
        target = plugin_dir / entry.version
        staging = Path(tempfile.mkdtemp(prefix=".install-", dir=plugin_dir))
        try:
            _extract(data, entry, staging / "package")
            if should_stop():
                raise InterruptedError("已取消扩展安装")
            if target.exists() or is_link(target):
                # Same version present (an earlier, possibly damaged install):
                # move it aside first so the rename below cannot fail half way.
                aside = staging / "previous"
                os.replace(target, aside)
            os.replace(staging / "package", target)
        except BaseException:
            if (staging / "previous").exists() and not target.exists():
                os.replace(staging / "previous", target)  # put the old one back
            raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        state = read_state()
        previous = state["plugins"].get(entry.plugin_id) or {}
        state["plugins"][entry.plugin_id] = {"version": entry.version, "state": "installed"}
        _write_state(state)
        old_version = str(previous.get("version") or "") if isinstance(previous, dict) else ""
        if old_version and old_version != entry.version:
            shutil.rmtree(plugin_dir / old_version, ignore_errors=True)
    _log.info("官方插件 %s %s 已安装，重启后生效", entry.plugin_id, entry.version)
    return {"id": entry.plugin_id, "version": entry.version, "restart": True}


def install_bundled(plugin_id: str) -> dict:
    """Install the package that ships with the app."""
    entry = load_catalog().get(plugin_id)
    if entry is None:
        raise OfficialPackageError("官方目录里没有这个插件")
    path = bundled_zip(entry)
    if path is None:
        raise OfficialPackageError("本程序没有随附这个插件包；可在管理页选择单独下载的插件包安装")
    return install_bytes(_read_zip(path), expected_id=plugin_id)


def _download_zip(entry: CatalogEntry, should_stop) -> bytes:
    url = f"{RELEASE_DOWNLOADS}/v{quote(entry.version, safe='')}/{quote(entry.archive, safe='')}"
    deadline = time.monotonic() + 60
    data = bytearray()
    try:
        with httpx.Client(verify=verified_ssl_context(), follow_redirects=True,
                          timeout=httpx.Timeout(15, connect=10)) as client:
            with client.stream("GET", url) as response:
                if response.status_code == 404:
                    raise OfficialPackageError("当前版本的扩展包尚未发布，请稍后重试或从本地文件安装")
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    if should_stop():
                        raise InterruptedError("已取消扩展下载")
                    if time.monotonic() >= deadline:
                        raise OfficialPackageError("扩展下载超时，请检查网络后重试")
                    if len(data) + len(chunk) > MAX_ZIP_BYTES:
                        raise OfficialPackageError("下载的插件包过大，已停止安装")
                    data.extend(chunk)
    except httpx.HTTPError as exc:
        if should_stop():
            raise InterruptedError("已取消扩展下载") from exc
        raise OfficialPackageError("扩展下载失败，请检查网络后重试，也可从本地文件安装") from exc
    return bytes(data)


def install_available(plugin_id: str, *, should_stop=lambda: False) -> dict:
    """User-requested install from the bundle or the matching official release."""
    entry = load_catalog().get(plugin_id)
    if entry is None:
        raise OfficialPackageError("当前程序构建不支持这个扩展，请使用包含该功能的程序包")
    lacking = missing_requirement(entry)
    if lacking:
        raise OfficialPackageError(f"当前程序构建缺少 {lacking}，请使用包含该功能的程序包")
    if should_stop():
        raise InterruptedError("已取消扩展安装")
    path = bundled_zip(entry)
    data = _read_zip(path) if path is not None else _download_zip(entry, should_stop)
    if should_stop():
        raise InterruptedError("已取消扩展安装")
    return install_bytes(data, expected_id=plugin_id, should_stop=should_stop)


def install_file(path: Path) -> dict:
    """Install a package zip the user picked; refused unless official."""
    path = Path(path)
    if not path.is_absolute():
        raise OfficialPackageError("请填写插件包的绝对路径")
    if not path.is_file() or path.suffix.lower() != ".zip":
        raise OfficialPackageError("请选择官方插件包（.zip）")
    return install_bytes(_read_zip(path))


def uninstall(plugin_id: str, *, stop=None) -> dict:
    """Remove the installed package. ``stop`` (called first) must stop the
    running plugin and return True once it has settled; if it cannot, the
    files stay. Data the plugin owns is kept (see delete_data)."""
    entry = load_catalog().get(plugin_id)
    with _lock:
        state = read_state()
        record = state["plugins"].get(plugin_id)
        if not isinstance(record, dict) or record.get("state") != "installed":
            raise OfficialPackageError("这个插件没有安装")
        if stop is not None and not stop():
            raise OfficialPackageError("插件仍在运行、没能停下，未卸载；请重启后再卸载")
        state["plugins"][plugin_id] = {"version": str(record.get("version") or ""), "state": "uninstalled"}
        _write_state(state)
        plugin_dir = base_dir() / plugin_id
        if plugin_dir.exists() and not is_link(plugin_dir):
            shutil.rmtree(plugin_dir, ignore_errors=True)
    _log.info("官方插件 %s 已卸载，重启后完全离开进程", plugin_id)
    return {"id": plugin_id, "title": entry.title if entry else plugin_id, "restart": True}


def data_paths(plugin_id: str) -> list[Path]:
    """The plugin's data under the data directory that exists now."""
    entry = load_catalog().get(plugin_id)
    if entry is None:
        return []
    root = get_personai_dir()
    return [root / rel for rel in entry.data if (root / rel).exists() or is_link(root / rel)]


def delete_data(plugin_id: str) -> dict:
    """Delete the plugin's own data files (settings, its database, its media).
    Conversations and memory in the core's stores are never touched. Only
    allowed when the plugin is not installed, so nothing is using the files."""
    if installed_version(plugin_id):
        raise OfficialPackageError("请先卸载并重启，再删除插件数据")
    removed = []
    root = get_personai_dir().resolve()
    for path in data_paths(plugin_id):
        resolved = path.parent.resolve() / path.name
        if root not in resolved.parents:
            raise OfficialPackageError("插件数据路径不在数据目录内")
        if is_link(path) or path.is_file():
            path.unlink()
        else:
            shutil.rmtree(path)
        removed.append(path.relative_to(get_personai_dir()).as_posix())
    return {"id": plugin_id, "removed": removed}


def _used_before(entry: CatalogEntry) -> bool:
    if entry.auto_install == "if-data":
        return bool(data_paths(entry.plugin_id))
    if entry.auto_install == "unless-disabled":
        from personai.config import load_app_config
        try:
            section = (load_app_config().get("plugins") or {}).get(entry.name)
        except Exception:  # noqa: BLE001 - unreadable config keeps the default
            return True
        return not (isinstance(section, dict) and section.get("enabled") is False)
    return False


def migrate_on_upgrade() -> list[str]:
    """Once per plugin: when PersonAI first runs with the official package
    available, install it for a user who used the feature before 0.3.x split
    it out (0014 section 5), so an upgrade does not silently drop QQ or Gal.
    A plugin the user later uninstalls is never reinstalled by this. Returns
    the plugin IDs installed now."""
    installed = []
    with _lock:
        state = read_state()
        for plugin_id, entry in load_catalog().items():
            if plugin_id in state["migrated"]:
                continue
            if plugin_id in state["plugins"]:
                state["migrated"].append(plugin_id)  # already decided by the user
                continue
            if bundled_zip(entry) is None:
                continue  # nothing shipped: decide again when a package ships
            if _used_before(entry):
                try:
                    install_bundled(plugin_id)
                    installed.append(plugin_id)
                except OfficialPackageError as exc:
                    _log.warning("升级时自动安装 %s 失败：%s", plugin_id, exc)
                    continue  # try again next start
                # The install wrote its own record; keep the decisions made so
                # far in this loop, which are not on disk yet.
                state = {**read_state(), "migrated": state["migrated"]}
            state["migrated"].append(plugin_id)
        _write_state(state)
    return installed

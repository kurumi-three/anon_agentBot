"""Official plugin packages: checking and loading (decision 0014).

An official package is PersonAI's own code for an optional feature (QQ, Gal).
It runs in this process, so only what the catalog shipped with the app lists
is loaded, and only after checking against that catalog:

- the catalog gives the entry point, the exact file set and every file's
  SHA-256; the package's own ``plugin.json`` is never the authority. Digests
  are over the file with line endings normalised to LF, so a Windows checkout
  (``core.autocrlf``) and the released package agree;
- the files are read once, checked, and executed from those checked bytes
  (``__pycache__`` is not used), so a file swapped after the check is not run;
- the package is imported under its own name, ``personai_official.<name>``,
  without adding its directory to ``sys.path``.

What this guards against, stated plainly: running anything the catalog does
not list, and running a damaged or altered package. Someone who can rewrite
this user's data directory can also rewrite its settings; that is not a
boundary against malware in the same account.

Source runs follow the install state exactly as packaged runs do: the app
loads only what is installed and checked, never the plugins' source tree.
``load_sources_for_development()`` exists for test code and developer
scripts run from a checkout; the app never calls it.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.abc
import importlib.machinery
import json
import os
import sys
import threading
import types
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Optional

from personai.common.log import get_logger
from personai.config import get_app_root, get_personai_dir

_log = get_logger("plugins.official")

NAMESPACE = "personai_official"
CATALOG_FILE = "official-plugins.json"
MAX_PACKAGE_FILES = 256
MAX_FILE_BYTES = 2_000_000


@dataclass(frozen=True)
class CatalogEntry:
    plugin_id: str
    name: str          # import name under NAMESPACE, and the source directory name
    title: str
    version: str
    entry: str         # "module:object", module relative to the package
    files: dict[str, str]  # relative POSIX path -> SHA-256 of the file
    requires: tuple[str, ...] = ()  # importable modules the app build must include
    archive: str = ""  # package zip file name
    sha256: str = ""   # SHA-256 of the whole package zip
    data: tuple[str, ...] = ()      # data paths it owns under the data directory
    auto_install: str = ""          # upgrade rule: "if-data" or "unless-disabled"
    channels: tuple[str, ...] = ()  # conversation channels it provides


@dataclass
class LoadResult:
    entry: CatalogEntry
    state: str                 # "loaded", "not-installed", "outdated", "rejected", "unavailable"
    reason: str = ""
    source: str = ""           # "installed" (the app), or "source" (tests and developer scripts)
    plugin: Any = None
    module: Any = None
    extras: dict = field(default_factory=dict)


class OfficialPackageError(RuntimeError):
    pass


def _catalog_path() -> Path:
    return get_app_root() / "personai" / "plugins" / CATALOG_FILE


def load_catalog(path: Optional[Path] = None) -> dict[str, CatalogEntry]:
    """The catalog shipped with the app, by plugin ID. Malformed means empty:
    nothing is loaded rather than something unchecked."""
    path = path or _catalog_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("schemaVersion") != 1 or not isinstance(raw.get("plugins"), list):
            raise ValueError("schema")
        entries = {}
        for item in raw["plugins"]:
            files = item["files"]
            if not isinstance(files, dict) or not files or len(files) > MAX_PACKAGE_FILES:
                raise ValueError("files")
            for rel, digest in files.items():
                _check_relative(rel)
                if not _is_digest(digest):
                    raise ValueError("digest")
            module, _, obj = str(item["entry"]).partition(":")
            if not module or not obj or module.replace(".", "/") + ".py" not in files:
                raise ValueError("entry")
            name = str(item["name"])
            if not name.isidentifier():
                raise ValueError("name")
            archive, sha256 = str(item.get("archive") or ""), str(item.get("sha256") or "")
            if archive != archive_name(name, str(item["version"])) or not _is_digest(sha256):
                raise ValueError("archive")
            data = tuple(str(value) for value in item.get("data") or ())
            for value in data:
                _check_data_path(value)
            auto_install = str(item.get("autoInstall") or "")
            if auto_install not in AUTO_INSTALL_RULES:
                raise ValueError("autoInstall")
            entry = CatalogEntry(str(item["id"]), name, str(item["title"]), str(item["version"]),
                                 str(item["entry"]), dict(files), tuple(item.get("requires") or ()),
                                 archive, sha256, data, auto_install,
                                 tuple(str(value) for value in item.get("channels") or ()))
            if entry.plugin_id in entries:
                raise ValueError("duplicate")
            entries[entry.plugin_id] = entry
        return entries
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _log.warning("官方插件目录无法读取或格式无效，不加载任何官方插件（%s）", type(exc).__name__)
        return {}


AUTO_INSTALL_RULES = ("if-data", "unless-disabled")


def archive_name(name: str, version: str) -> str:
    """The package zip's file name; the catalog must use exactly this."""
    return f"personai-plugin-{name}-{version}.zip"


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _check_relative(rel: str) -> None:
    path = PurePosixPath(rel)
    if (not rel or path.is_absolute() or any(part in ("", ".", "..") for part in rel.split("/"))
            or "\\" in rel or ":" in rel or not rel.endswith(".py")):
        raise ValueError("path")


def _check_data_path(rel: str) -> None:
    """A data path the plugin owns, relative to the data directory, inside it."""
    path = PurePosixPath(rel)
    if (not rel or path.is_absolute() or any(part in ("", ".", "..") for part in rel.split("/"))
            or "\\" in rel or ":" in rel or rel.split("/")[0] in ("plugins", "agent-sessions.db", "app-config.json")):
        raise ValueError("data")


def normalized(data: bytes) -> bytes:
    """Source text with CRLF and lone CR turned into LF: what digests cover
    and what is executed."""
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def file_digest(data: bytes) -> str:
    return hashlib.sha256(normalized(data)).hexdigest()


def installed_dir(entry: CatalogEntry) -> Path:
    return get_personai_dir() / "plugins" / "official" / entry.plugin_id / entry.version


def source_dir(entry: CatalogEntry) -> Path:
    """The plugin's directory in a source checkout (decision 0014 step 2)."""
    return get_app_root() / "plugins" / entry.name


def is_link(path: Path) -> bool:
    """A symlink or a Windows junction / reparse point, dangling or not.
    Reads the entry itself (lstat), never its target, so a dangling link is
    still a link; a path with no entry at all is not."""
    if path.is_symlink():
        return True
    if hasattr(path, "is_junction") and path.is_junction():
        return True
    if os.name == "nt":
        try:
            return bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
        except FileNotFoundError:
            return False
        except OSError:
            return True  # cannot tell: treat as a link, never as a plain directory
    return False


def read_checked(directory: Path, entry: CatalogEntry, base: Optional[Path] = None) -> dict[str, bytes]:
    """Read the installed package and check it against the catalog.

    The package is exactly the catalog's ``.py`` files plus the root
    ``plugin.json``, which must match the catalog's identity for this plugin
    (its ID, name, version and entry point). Anything else in the directory
    is refused, including non-Python files such as ``.pyd``, ``.dll`` or
    stray notes, and any link, dangling or not, at the version directory
    itself or at any directory between it and ``base`` (the install root).
    Inside ``__pycache__`` only plain ``.pyc`` files are tolerated, an IDE or
    ``compileall`` may leave them; they are never read or executed, and
    anything else there is refused. Returns the checked bytes, line endings
    normalised.
    """
    # Every directory from the install root down to the version directory.
    # Links first: a dangling link does not "exist", and must be refused as
    # a link, not reported as "not installed".
    chain = [directory]
    if base is not None:
        base = base.absolute()
        current = directory.absolute()
        while current != base and current.parent != current:
            current = current.parent
            chain.append(current)
    for node in chain:
        if is_link(node):
            raise OfficialPackageError(f"安装路径含有链接：{node.name}")
    if not directory.exists():
        raise OfficialPackageError("未安装")
    if not directory.is_dir():
        raise OfficialPackageError("安装目录不是文件夹")
    found: dict[str, Path] = {}
    for path in directory.rglob("*"):
        parts = path.relative_to(directory).parts
        rel = "/".join(parts)
        if is_link(path):
            raise OfficialPackageError(f"含有链接：{rel}")
        if "__pycache__" in parts[:-1]:
            if parts[-2] == "__pycache__" and path.suffix == ".pyc" and path.is_file():
                continue  # tolerated, never read: modules come from the checked bytes
            raise OfficialPackageError(f"__pycache__ 中只允许 .pyc：{rel}")
        if path.is_dir():
            continue
        if path.name == "plugin.json" and "/" not in rel:
            continue  # checked below against the catalog
        if rel in entry.files and path.suffix == ".py":
            found[rel] = path
            if len(found) > MAX_PACKAGE_FILES:
                raise OfficialPackageError("文件数量超过上限")
            continue
        raise OfficialPackageError(f"多出官方目录没有列出的文件：{rel}")
    missing = sorted(set(entry.files) - set(found))
    if missing:
        raise OfficialPackageError("缺少文件：" + "、".join(missing[:5]))
    manifest = directory / "plugin.json"
    if not manifest.is_file():
        raise OfficialPackageError("缺少 plugin.json")
    _check_manifest(manifest, entry)
    checked: dict[str, bytes] = {}
    for rel, expected in entry.files.items():
        data = found[rel].read_bytes()
        if len(data) > MAX_FILE_BYTES:
            raise OfficialPackageError(f"文件过大：{rel}")
        text = normalized(data)
        if hashlib.sha256(text).hexdigest() != expected:
            raise OfficialPackageError(f"文件与官方目录不符：{rel}")
        checked[rel] = text
    return checked


def _check_manifest(path: Path, entry: CatalogEntry) -> None:
    """The package's own plugin.json is display metadata only; it must agree
    with the catalog, and a disagreement refuses the package."""
    try:
        raw = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, UnicodeError):
        raise OfficialPackageError("plugin.json 无法读取") from None
    expected = {"id": entry.plugin_id, "name": entry.name, "version": entry.version, "entry": entry.entry}
    for key, value in expected.items():
        if not isinstance(raw, dict) or raw.get(key) != value:
            raise OfficialPackageError(f"plugin.json 与官方目录不一致：{key}")


def read_source(directory: Path) -> dict[str, bytes]:
    """Developer option: read the source tree as is, without checking."""
    files = {}
    for path in directory.rglob("*.py"):
        if "__pycache__" not in path.relative_to(directory).parts:
            files[path.relative_to(directory).as_posix()] = path.read_bytes()
    if not files:
        raise OfficialPackageError("源码目录为空")
    return files


class _CheckedLoader(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Serves one package's modules, by full name, from bytes already checked."""

    def __init__(self, package: str, files: dict[str, bytes], label: str) -> None:
        self.package, self.files, self.label = package, files, label

    def _locate(self, fullname: str):
        if fullname == self.package:
            parts: list[str] = []
        elif fullname.startswith(self.package + "."):
            parts = fullname[len(self.package) + 1:].split(".")
        else:
            return None
        init = "/".join(parts + ["__init__.py"])
        if init in self.files:
            return init, True
        if parts and "/".join(parts) + ".py" in self.files:
            return "/".join(parts) + ".py", False
        return None

    def find_spec(self, fullname, path=None, target=None):
        hit = self._locate(fullname)
        if hit is None:
            return None
        rel, is_package = hit
        spec = importlib.machinery.ModuleSpec(fullname, self, origin=f"{self.label}/{rel}", is_package=is_package)
        if is_package:
            spec.submodule_search_locations = []
        return spec

    def create_module(self, spec):
        return None

    def exec_module(self, module) -> None:
        rel, _ = self._locate(module.__name__)
        code = compile(self.files[rel], f"<{self.label}>/{rel}", "exec", dont_inherit=True)
        exec(code, module.__dict__)


_installed: dict[str, _CheckedLoader] = {}
# Successful loads by plugin ID. A package loads once per process: later calls
# get the same plugin and module and execute nothing new, so files changed on
# disk afterwards (an install or update) take effect after a restart.
_loaded: dict[str, "LoadResult"] = {}
_lock = threading.Lock()


def _namespace() -> types.ModuleType:
    module = sys.modules.get(NAMESPACE)
    if module is None:
        module = types.ModuleType(NAMESPACE)
        module.__path__ = []  # a package with no directory: children come from loaders only
        sys.modules[NAMESPACE] = module
    return module


def import_checked(entry: CatalogEntry, files: dict[str, bytes], label: str):
    """Import the catalog entry point from ``files`` under NAMESPACE.<name>.
    Returns the entry object (e.g. the plugin class) and its module.

    If anything fails, the loader, every module it imported and the record
    of the package are removed, so the error is the real one and a later
    load is not refused as "already loaded"."""
    package = f"{NAMESPACE}.{entry.name}"
    with _lock:
        if package in _installed:
            raise OfficialPackageError("同一进程内已经载入过这个插件包，需重启后再载入")
        _namespace()
        loader = _CheckedLoader(package, files, label)
        sys.meta_path.insert(0, loader)
        _installed[package] = loader
    module_name, _, obj = entry.entry.partition(":")
    try:
        module = importlib.import_module(f"{package}.{module_name}")
        return getattr(module, obj), module
    except BaseException:
        _discard(package, loader)
        raise


def _discard(package: str, loader) -> None:
    """Undo one package's import: its loader, its modules, its record."""
    with _lock:
        if loader in sys.meta_path:
            sys.meta_path.remove(loader)
        for name in [n for n in sys.modules if n == package or n.startswith(package + ".")]:
            del sys.modules[name]
        _installed.pop(package, None)


def missing_requirement(entry: CatalogEntry) -> str:
    """A module this app build lacks for the plugin, or ""."""
    import importlib.util
    for name in entry.requires:
        try:
            if importlib.util.find_spec(name) is None:
                return name
        except (ImportError, ValueError):
            return name
    return ""


def load(entry: CatalogEntry) -> LoadResult:
    """Check and import one official plugin. Never raises: every failure is a
    result with a reason, and the core runs on without the plugin. A plugin
    already loaded in this process is returned as is."""
    with _lock:
        earlier = _loaded.get(entry.plugin_id)
    if earlier is not None:
        return earlier
    try:
        # Only what the install record names counts as installed, so a
        # half-finished install or update is never picked up.
        from personai.plugins.official_install import installed_version
        recorded = installed_version(entry.plugin_id)
        if not recorded:
            raise OfficialPackageError("未安装")
        if recorded != entry.version:
            return LoadResult(entry, "outdated", f"已安装 {recorded}，本程序需要 {entry.version}；请更新插件")
        files, source = read_checked(installed_dir(entry), entry, get_personai_dir() / "plugins" / "official"), "installed"
        label = f"official:{entry.plugin_id}@{entry.version}"
    except OfficialPackageError as exc:
        state = "not-installed" if str(exc) == "未安装" else "rejected"
        return LoadResult(entry, state, str(exc))
    except OSError as exc:
        return LoadResult(entry, "rejected", f"读取失败（{type(exc).__name__}）")
    lacking = missing_requirement(entry)
    if lacking:
        return LoadResult(entry, "unavailable", f"本程序构建没有包含所需的 {lacking}")
    try:
        plugin, module = import_checked(entry, files, label)
    except OfficialPackageError as exc:
        return LoadResult(entry, "rejected", str(exc), source)
    except Exception as exc:  # noqa: BLE001 - a broken package leaves the core running
        _log.warning("官方插件 %s 导入失败", entry.plugin_id, exc_info=True)
        return LoadResult(entry, "rejected", f"导入失败（{type(exc).__name__}）", source)
    result = LoadResult(entry, "loaded", "", source, plugin, module)
    with _lock:
        _loaded[entry.plugin_id] = result
    return result


def is_available(plugin_id: str) -> bool:
    """Whether the plugin's code is in this process and still installed, so
    its settings and the capabilities it provides mean something now
    (decision 0014: an install takes effect after a restart; an uninstall
    stops the plugin at once). Loads from source for tests and developer
    scripts count as available."""
    with _lock:
        result = _loaded.get(plugin_id)
    if result is None:
        return False
    if result.source != "installed":
        return True
    from personai.plugins.official_install import installed_version
    return installed_version(plugin_id) == result.entry.version


def load_sources_for_development() -> None:
    """Make every catalog plugin importable as ``personai_official.<name>`` from
    the source tree, for test code and developer scripts run from a checkout.
    The app never calls this: it loads only what is installed. Idempotent."""
    if getattr(sys, "frozen", False):
        raise OfficialPackageError("打包版本不从源码载入插件")
    for entry in load_catalog().values():
        with _lock:
            if entry.plugin_id in _loaded:
                continue
        try:
            files = read_source(source_dir(entry))
        except (OfficialPackageError, OSError) as exc:
            raise OfficialPackageError(f"无法从源码载入 {entry.plugin_id}：{exc}") from exc
        plugin, module = import_checked(entry, files, f"source:{entry.name}")
        with _lock:
            _loaded[entry.plugin_id] = LoadResult(entry, "loaded", "", "source", plugin, module)


def reset_for_tests(names=None) -> None:
    """Drop loaders and modules imported by this module (tests only); only the
    given package names (e.g. ``{"demo"}``) when given."""
    with _lock:
        for package, loader in list(_installed.items()):
            if names is not None and package.rpartition(".")[2] not in names:
                continue
            if loader in sys.meta_path:
                sys.meta_path.remove(loader)
            for name in [n for n in sys.modules if n == package or n.startswith(package + ".")]:
                del sys.modules[name]
            del _installed[package]
        for plugin_id, result in list(_loaded.items()):
            if names is None or result.entry.name in names:
                del _loaded[plugin_id]

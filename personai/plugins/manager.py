"""Plugin installation, explicit trust, cached tool discovery and lifecycle.

Plugin declarations are NOT an OS sandbox. The host stores an explicit trust
policy per plugin and derives tool confirmation requirements from that policy.

python-stdio plugins run in one of two host-wide modes (decision 0008), chosen
by ``tools.pluginIsolation``: ``trusted`` (the user-chosen interpreter) or
``sandboxed`` (inside the OS sandbox, on the runtime in ``tools.isolatedRuntime``
or else the one shipped with the portable build, checked against its pin).
Any unusable sandboxed configuration refuses; nothing falls back to trusted.
Each enable records its mode and runtime identity, and a call made after either
changes is refused until the plugin is enabled again. command-stdio plugins
always use the trusted launch.
"""
from __future__ import annotations
from personai.tools.capabilities import ToolCapabilities

import copy
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from ..common.log import get_logger
from ..common.storage import replace_file
from ..config import atomic_write_json, get_personai_dir
from . import bundled_runtime
from .config_store import PluginConfigStore, schema_fields
from .event_subscriptions import PluginEventSubscriptions
from .http_client import MCPHttpClient
from .mcp_import import parse_mcp_servers_json
from .package import (
    ID_RE,
    PluginError,
    discover_skill_files,
    inspect_package,
    manifest_from,
    reject_link,
    safe_relative,
    skills_digest,
)
from .stdio import MCPProcess, PersistentMCPSession

MAX_PLUGINS = 16
MAX_TOOLS = 8
MAX_ACTIVE_TOOLS = 48
MAX_CONCURRENT = 2
DISCOVERY_TIMEOUT = 20.0
COMMAND_DISCOVERY_TIMEOUT = 120.0
CALL_TIMEOUT = 45.0
POOL_IDLE_TTL = 300.0
UPGRADE_DRAIN_TIMEOUT = CALL_TIMEOUT + 10.0
TRUST_POLICIES = ("ask", "auto-read", "auto-all")
ANNOTATION_HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")


class PluginRevisionConflict(PluginError):
    """A change was based on an outdated plugin generation."""


class PluginUpgradeCancelled(PluginError):
    """The upgrade stopped before the package and state were committed."""


def _same_package_source(previous: str, selected: str) -> bool:
    if previous == selected:
        return True
    try:
        a, b = urlsplit(previous), urlsplit(selected)
        return (a.scheme == b.scheme == "https" and a.hostname == b.hostname
                and (a.port or 443) == (b.port or 443))
    except ValueError:
        return False


def _contains_secret(value, secrets: tuple[str, ...]) -> bool:
    if isinstance(value, str):
        return any(secret in value for secret in secrets)
    if isinstance(value, dict):
        return any(_contains_secret(key, secrets) or _contains_secret(item, secrets)
                   for key, item in value.items())
    if isinstance(value, list):
        return any(_contains_secret(item, secrets) for item in value)
    return False


def _tool_changes(previous: list[dict], discovered: list[dict]) -> dict[str, list[str]]:
    old = {tool["name"]: tool for tool in previous}
    new = {tool["name"]: tool for tool in discovered}
    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "changed": sorted(
            name for name in old.keys() & new.keys()
            if json.dumps(old[name], sort_keys=True) != json.dumps(new[name], sort_keys=True)
        ),
    }


def _annotations(raw) -> dict:
    if not isinstance(raw, dict):
        raise PluginError("插件工具 annotations 必须是对象。")
    hints = {}
    for key in ANNOTATION_HINTS:
        if key in raw:
            if type(raw[key]) is not bool:
                raise PluginError(f"插件工具 {key} 必须是布尔值。")
            hints[key] = raw[key]
    return hints


def _scrub_secrets(text: str, secrets: tuple[str, ...]) -> str:
    if not secrets or not text:
        return text
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text


def _tool_policy(policy: str, tool: dict) -> tuple[bool, str]:
    if policy == "auto-all":
        return False, "medium"
    hints = tool.get("annotations", {})
    if policy == "auto-read" and hints.get("readOnlyHint") is True and hints.get("destructiveHint") is not True:
        return False, "low"
    return True, "high"


def default_python() -> str:
    # A frozen PersonAI executable is not a Python interpreter.
    return "" if getattr(sys, "frozen", False) else str(Path(sys.executable).resolve())


def _invalidate():
    from ..tools.registry import invalidate_default_registry
    invalidate_default_registry()


MAX_RUNTIME_FILES = 2000


def runtime_fingerprint(runtime_dir: Path) -> str:
    """Identity of a runtime directory: relative path and size of every file,
    plus the full content of each ``._pth`` file (which fixes the module search
    path). Changing, adding or removing a file changes the identity. Not a
    content hash of every file: the plugin cannot write the runtime, and the
    shipped runtime is hash-checked separately when it is unpacked."""
    digest = hashlib.sha256()
    count = 0
    for path in sorted(p for p in runtime_dir.rglob("*") if p.is_file()):
        count += 1
        if count > MAX_RUNTIME_FILES:
            raise PluginError("受限运行时目录文件过多，无法确认其内容。")
        relative = path.relative_to(runtime_dir).as_posix()
        digest.update(f"{relative}\0{path.stat().st_size}\0".encode("utf-8"))
        if path.suffix == "._pth":
            digest.update(path.read_bytes())
    if count == 0:
        raise PluginError("受限运行时目录为空。")
    return digest.hexdigest()


def _launch_mode() -> dict:
    """The current host launch mode for python-stdio plugins.

    Returns ``{"mode": "trusted"}`` or ``{"mode": "sandboxed", "runtime": str,
    "interpreter": Path, "fingerprint": str}``. Raises PluginError for any
    unusable sandboxed configuration; it never degrades to trusted.
    """
    from ..tools.policy import plugin_isolation_setting
    from personai.security.execution import process_sandbox
    setting = plugin_isolation_setting()
    if setting.error:
        raise PluginError(setting.error + " 插件未启动。")
    if setting.mode == "trusted":
        return {"mode": "trusted"}
    sandbox = process_sandbox()
    if not sandbox.available():
        notes = "；".join(sandbox.guarantee().notes) or "当前平台不支持受限插件执行。"
        raise PluginError(f"已选择受限模式，但{notes} 插件未启动。")
    interpreter = setting.runtime / "python.exe"
    if not interpreter.is_file():
        raise PluginError("受限运行时目录中没有 python.exe；插件未启动。")
    if bundled_runtime.is_bundled(setting.runtime):
        reason = bundled_runtime.check_bundled(setting.runtime)
        if reason:
            raise PluginError(f"内置受限运行时与发布清单不符（{reason}），可能已损坏或被改动；插件未启动。"
                              "请重新解压便携包。")
    return {"mode": "sandboxed", "runtime": str(setting.runtime), "interpreter": interpreter,
            "fingerprint": runtime_fingerprint(setting.runtime)}


def _isolation_record(launch: dict) -> dict:
    """The part of a launch mode stored with the plugin record at enable time."""
    if launch["mode"] == "trusted":
        return {"mode": "trusted"}
    return {"mode": "sandboxed", "runtime": launch["runtime"], "fingerprint": launch["fingerprint"]}


def isolation_status() -> dict:
    """Host-wide launch mode for python-stdio plugins, for the admin page."""
    from ..tools.policy import plugin_isolation_setting
    setting = plugin_isolation_setting()
    runtime = str(setting.runtime) if setting.runtime else ""
    bundled = str(bundled_runtime.bundled_runtime_dir() or "")
    try:
        launch = _launch_mode()
    except PluginError as exc:
        return {"mode": setting.mode, "runtime": runtime, "available": False, "reason": str(exc),
                "bundledRuntime": bundled}
    return {"mode": launch["mode"], "runtime": launch.get("runtime", ""), "available": True, "reason": "",
            "bundledRuntime": bundled}


def _tool_name(plugin_id, tool):
    digest = hashlib.sha256((plugin_id + ":" + tool).encode()).hexdigest()[:8]
    stem = re.sub(r"[^a-zA-Z0-9_]", "_", tool)[:22]
    return f"plg_{plugin_id.replace('-', '_')}__{stem}_{digest}"


def _discover(rpc, *, secrets: tuple[str, ...] = (), allow_empty: bool = False) -> list[dict]:
    tools, names, cursor = [], set(), None
    for _ in range(MAX_TOOLS + 1):
        reply = rpc.request("tools/list", {"cursor": cursor} if cursor else {})
        page = reply.get("tools")
        if not isinstance(page, list):
            raise PluginError("插件没有返回有效的工具列表。")
        for raw in page:
            if not isinstance(raw, dict):
                raise PluginError("插件工具说明无效。")
            name, schema = raw.get("name"), raw.get("inputSchema")
            description = raw.get("description", "")
            if (not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", name)
                    or name in names or len(tools) >= MAX_TOOLS
                    or not isinstance(description, str) or len(description) > 2000
                    or not isinstance(schema, dict) or schema.get("type") != "object"):
                raise PluginError("插件工具名称、参数或数量不符合限制（最多 8 项）。")
            schema_json = json.dumps(schema, ensure_ascii=False, allow_nan=False)
            if len(schema_json) > 8000:
                raise PluginError("插件工具参数格式过大。")
            # A tool name or Schema key cannot be redacted without changing
            # the tool contract. Reject credential echoes before caching it.
            if secrets and _contains_secret([name, description, schema], secrets):
                raise PluginError("插件工具声明包含敏感凭据，已拒绝加载。")
            raw_annotations = raw.get("annotations")
            tools.append({"name": name, "description": description[:600], "inputSchema": schema,
                          "annotations": _annotations({} if raw_annotations is None else raw_annotations)})
            names.add(name)
        next_cursor = reply.get("nextCursor")
        if not next_cursor:
            if not tools and not allow_empty:
                raise PluginError("插件没有提供可调用的工具。")
            return tools
        if not isinstance(next_cursor, str) or len(next_cursor) > 1000 or next_cursor == cursor:
            raise PluginError("无效的插件工具分页。")
        cursor = next_cursor
    raise PluginError("插件工具分页过多。")


def _extract_content_text(result: dict) -> str:
    content = result.get("content", [])
    if not isinstance(content, list) or len(content) > 32:
        raise PluginError("插件返回了无效的内容列表。")
    texts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            raise PluginError("插件返回了无效的内容项。")
        item_type = item.get("type")
        if item_type == "text" and isinstance(item.get("text"), str):
            texts.append(item["text"])
        elif item_type == "resource" and isinstance(item.get("resource"), dict):
            res = item["resource"]
            if isinstance(res.get("text"), str):
                uri = str(res.get("uri") or "").strip()
                prefix = f"[resource {uri}]\n" if uri else ""
                texts.append(prefix + res["text"])
            else:
                mime = str(res.get("mimeType") or "binary")
                texts.append(f"[非文本资源: {mime}]")
        elif item_type in ("image", "audio"):
            mime = str(item.get("mimeType") or item_type)
            texts.append(f"[{item_type} 结果: {mime}]")
        else:
            raise PluginError("不支持的 MCP 结果项类型。")
    text = "\n".join(texts)
    if not text.strip() or len(text) > 32_000:
        raise PluginError("插件结果为空或超过 32000 字符。")
    return text


class PluginManager:
    def __init__(self, root: Path | None = None, *, pool_idle_ttl: float = POOL_IDLE_TTL, secret_store=None):
        self.root = Path(root or (get_personai_dir() / "plugins")).absolute()
        self._lock = threading.RLock()
        self._operations = threading.Condition(self._lock)
        self._upgrading: set[str] = set()
        self._active: dict[str, MCPProcess | MCPHttpClient | PersistentMCPSession] = {}
        self._pool: dict[str, tuple[str, PersistentMCPSession]] = {}
        self._pool_idle_ttl = float(pool_idle_ttl)
        self._closed = False
        self._events = PluginEventSubscriptions(self._deliver_event)
        self._config = PluginConfigStore(self.root, secret_store=secret_store)

    def _path(self, *parts: str) -> Path:
        path = self.root.joinpath(*parts)
        base = self.root.resolve()
        if not path.resolve().is_relative_to(base):
            raise PluginError("插件存储路径超出管理目录。")
        for item in [self.root, *reversed(path.parents), path]:
            if item == self.root or self.root in item.parents:
                if item.exists() or item.is_symlink():
                    reject_link(item)
        return path

    def _read(self) -> dict:
        path = self._path("state.json")
        if not path.exists():
            return {"schemaVersion": 1, "plugins": {}}
        try:
            if path.stat().st_size > 1_000_000:
                raise ValueError("too large")
            state = json.loads(path.read_text("utf-8"))
            if state.get("schemaVersion") != 1 or not isinstance(state.get("plugins"), dict):
                raise ValueError("invalid")
            if len(state["plugins"]) > MAX_PLUGINS:
                raise ValueError("too many")
            for plugin_id, record in state["plugins"].items():
                if not isinstance(plugin_id, str) or not ID_RE.fullmatch(plugin_id) or not isinstance(record, dict):
                    raise ValueError("invalid record")
                if record.get("id") != plugin_id or type(record.get("enabled")) is not bool:
                    raise ValueError("invalid identity/state")
                if any(not isinstance(record.get(key), str) for key in ("digest", "generation", "python", "error")):
                    raise ValueError("invalid fields")
                if not re.fullmatch(r"[a-f0-9]{64}", record["digest"]) or not re.fullmatch(r"[a-f0-9]{32}", record["generation"]):
                    raise ValueError("invalid fingerprint")
                policy = record.setdefault("trustPolicy", "ask")
                if policy not in TRUST_POLICIES:
                    raise ValueError("invalid trust policy")
                manifest = record.get("manifest")
                if not isinstance(manifest, dict) or not isinstance(manifest.get("runtime"), dict):
                    raise ValueError("invalid manifest")
                runtime = manifest["runtime"]
                manifest_bytes = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                synth_files: dict[str, bytes] = {"plugin.json": manifest_bytes}
                if runtime.get("kind") not in ("command-stdio", "http"):
                    synth_files[safe_relative(runtime.get("entry"))] = b""
                skills_decl = manifest.get("skills")
                if isinstance(skills_decl, dict):
                    if isinstance(skills_decl.get("files"), list):
                        for rel in skills_decl["files"]:
                            synth_files[safe_relative(rel)] = b""
                    else:
                        synth_files["SKILL.md"] = b""
                manifest_from(synth_files)
                if manifest["id"] != plugin_id:
                    raise ValueError("manifest identity mismatch")
                if "devLink" in record:
                    if type(record["devLink"]) is not bool:
                        raise ValueError("invalid devLink")
                    if record["devLink"]:
                        dev_path = record.get("devPath")
                        if not isinstance(dev_path, str) or not dev_path.strip() or not Path(dev_path).is_absolute():
                            raise ValueError("invalid devPath")
                if "skillFiles" in record:
                    sfiles = record["skillFiles"]
                    if not isinstance(sfiles, list) or any(not isinstance(s, str) for s in sfiles):
                        raise ValueError("invalid skillFiles")
                isolation = record.get("isolation")
                if isolation is not None and isolation != {"mode": "trusted"} and not (
                        isinstance(isolation, dict) and set(isolation) == {"mode", "runtime", "fingerprint"}
                        and isolation["mode"] == "sandboxed" and isinstance(isolation["runtime"], str)
                        and isinstance(isolation["fingerprint"], str)
                        and re.fullmatch(r"[a-f0-9]{64}", isolation["fingerprint"])):
                    raise ValueError("invalid isolation")
                tools = record.get("tools")
                if not isinstance(tools, list) or len(tools) > MAX_TOOLS or (
                        record["enabled"] and not tools and not manifest.get("eventSubscriptions")):
                    raise ValueError("invalid tools")
                names = set()
                for tool in tools:
                    if (not isinstance(tool, dict) or not isinstance(tool.get("name"), str)
                            or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", tool["name"])
                            or tool["name"] in names or not isinstance(tool.get("description"), str)
                            or not isinstance(tool.get("inputSchema"), dict)
                            or tool["inputSchema"].get("type") != "object"):
                        raise ValueError("invalid tool")
                    tool["annotations"] = _annotations(tool.get("annotations", {}))
                    names.add(tool["name"])
        except (ValueError, KeyError, TypeError, AttributeError, OSError, PluginError) as exc:
            raise PluginError("插件状态文件损坏，已停止加载；请勿直接删除个人插件数据。") from exc
        for plugin_id, record in state["plugins"].items():
            if plugin_id not in self._upgrading:
                self._recover_upgrade(record)
        return state

    def _write(self, state):
        if len(json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")) > 1_000_000:
            raise PluginError("插件状态缓存过大，请先卸载不需要的插件。")
        self._path().mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._path("state.json"), state)
        self._events.configure(state["plugins"])

    def start_events(self, bus) -> None:
        with self._lock:
            if not self._closed:
                self._events.configure(self._read()["plugins"])
                self._events.start(bus)

    def admin_pages(self) -> list[dict]:
        with self._lock:
            pages = []
            for key, row in sorted(self._read()["plugins"].items()):
                manifest = row["manifest"]
                if page := manifest.get("adminPage"):
                    pages.append({"kind": "community", "id": f"community-{key}", "owner": key,
                                  "group": "plugins", "label": page["label"], "title": manifest["name"],
                                  "description": manifest["description"]})
            return pages

    def admin_page_status(self, plugin_id: str) -> dict:
        with self._lock:
            row = self._record(self._read(), plugin_id)
            manifest = row["manifest"]
            if "adminPage" not in manifest:
                raise PluginError("插件未声明设置页。")
            return {"enabled": row["enabled"], "version": manifest["version"],
                    "hasConfigSchema": bool(schema_fields(manifest)), "error": row["error"],
                    "eventSubscriptions": manifest.get("eventSubscriptions", []),
                    "eventStatus": self._events.status(plugin_id)}

    def list_plugins(self) -> list[dict]:
        with self._lock:
            state = self._read()
            rows = []
            for key, value in sorted(state["plugins"].items()):
                row = copy.deepcopy(value)
                for tool in row["tools"]:
                    tool["requiresConfirmation"] = _tool_policy(row["trustPolicy"], tool)[0]
                row["upgrading"] = key in self._upgrading
                if row["manifest"].get("eventSubscriptions"):
                    row["eventStatus"] = self._events.status(key)
                row["busy"] = key in self._active or row["upgrading"]
                pooled = self._pool.get(key)
                row["connected"] = bool(pooled and pooled[1].is_alive())
                fields = schema_fields(row["manifest"])
                row["hasConfigSchema"] = bool(fields)
                if fields:
                    try:
                        cfg = self._config.snapshot(key, row["manifest"])
                        row["missingRequiredConfig"] = cfg["missingRequired"]
                    except PluginError:
                        row["missingRequiredConfig"] = [f["key"] for f in fields if f.get("required")]
                else:
                    row["missingRequiredConfig"] = []
                skill_files = list(row.get("skillFiles") or [])
                if not skill_files:
                    try:
                        pkg_dir = self._package_dir(row)
                        if (pkg_dir / "SKILL.md").is_file():
                            skill_files = ["SKILL.md"]
                    except (PluginError, OSError):
                        pass
                row["skillFiles"] = skill_files
                row["skillCount"] = len(skill_files)
                rows.append(row)
            return rows

    def _config_revision(self, record: dict, cfg_snapshot: dict) -> str:
        raw = f"{record['generation']}:{cfg_snapshot['revision']}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def get_plugin_config(self, plugin_id: str) -> dict:
        with self._lock:
            state = self._read()
            record = self._record(state, plugin_id)
            cfg = self._config.snapshot(plugin_id, record["manifest"])
            return {
                "id": plugin_id,
                "name": record["manifest"]["name"],
                "fields": cfg["fields"],
                "values": cfg["values"],
                "storedSecrets": cfg["storedSecrets"],
                "missingRequired": cfg["missingRequired"],
                "trustPolicy": record["trustPolicy"],
                "generation": record["generation"],
                "revision": self._config_revision(record, cfg),
            }

    def save_plugin_config(
        self,
        plugin_id: str,
        *,
        values: dict,
        clear_secrets: list[str] | tuple[str, ...] = (),
        expected_revision: str = "",
        trust_policy: str | None = None,
    ) -> dict:
        if trust_policy is not None and trust_policy not in TRUST_POLICIES:
            raise PluginError("无效的插件信任策略。")
        with self._lock:
            self._require_available(plugin_id)
            state = self._read()
            record = self._record(state, plugin_id)
            current_cfg = self._config.snapshot(plugin_id, record["manifest"])
            current_rev = self._config_revision(record, current_cfg)
            if not expected_revision or expected_revision != current_rev:
                raise PluginRevisionConflict("插件配置已变化，请刷新后重新保存。")
            saved_cfg = self._config.save(plugin_id, record["manifest"], values, clear_secrets=clear_secrets)
            policy_changed = trust_policy is not None and trust_policy != record["trustPolicy"]
            updates: dict = {"generation": uuid.uuid4().hex}
            if policy_changed:
                updates["trustPolicy"] = trust_policy
            record.update(updates)
            self._write(state)
            self._stop_plugin_locked(plugin_id, cancel_active=True)
            result = {
                "id": plugin_id,
                "name": record["manifest"]["name"],
                "fields": saved_cfg["fields"],
                "values": saved_cfg["values"],
                "storedSecrets": saved_cfg["storedSecrets"],
                "missingRequired": saved_cfg["missingRequired"],
                "trustPolicy": record["trustPolicy"],
                "generation": record["generation"],
                "revision": self._config_revision(record, saved_cfg),
            }
        _invalidate()
        return result

    def _record(self, state, plugin_id):
        if not isinstance(plugin_id, str) or not ID_RE.fullmatch(plugin_id):
            raise PluginError("无效的插件 ID。")
        record = state["plugins"].get(plugin_id)
        if not isinstance(record, dict):
            raise PluginError("插件未安装。")
        return record

    def _remove_package(self, path: Path):
        # Only managed staging/package dirs; never remove plugin data here.
        packages = self._path("packages")
        if path.parent != packages or path.resolve().parent != packages.resolve():
            raise PluginError("拒绝删除管理目录外的文件。")
        reject_link(path)
        for root, dirs, files in os.walk(path, followlinks=False):
            for name in dirs + files:
                reject_link(Path(root) / name)
        shutil.rmtree(path)

    def _discard_upgrade_dir(self, path: Path) -> None:
        if path.exists() or path.is_symlink():
            try:
                self._remove_package(path)
            except (OSError, PluginError) as exc:
                get_logger("plugins").warning("升级临时目录清理失败（%s）：%s", type(exc).__name__, path.name)

    def _recover_upgrade(self, record: dict) -> None:
        """Use the committed state to finish or undo a directory swap."""
        if record.get("devLink"):
            return
        plugin_id = record["id"]
        packages = self.root / "packages"
        backup_name = f".upgrade-backup-{plugin_id}"
        stage_name = f".upgrade-stage-{plugin_id}"
        backup = packages / backup_name
        stage = packages / stage_name
        if backup.exists() or backup.is_symlink():
            try:
                backup = self._path("packages", backup_name)
                destination = self._path("packages", plugin_id)
                try:
                    self._verify_manifest_package(record, package=destination)
                except (OSError, PluginError):
                    self._verify_manifest_package(record, package=backup)
                    if destination.exists():
                        if stage.exists() or stage.is_symlink():
                            raise PluginError("升级暂存目录仍被占用。")
                        replace_file(destination, self._path("packages", stage_name))
                    replace_file(backup, destination)
            except (OSError, PluginError) as exc:
                raise PluginError(f"插件「{plugin_id}」的升级恢复失败，旧包备份已保留。") from exc
            self._discard_upgrade_dir(backup)
        self._discard_upgrade_dir(stage)

    def _write_package(self, directory: Path, files: dict[str, bytes]) -> None:
        for name, content in files.items():
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

    def install(self, source: Path, *, source_label: str | None = None,
                market_source: str | None = None) -> dict:
        manifest, files, digest = inspect_package(source)
        plugin_id = manifest["id"]
        with self._lock:
            if self._closed:
                raise PluginError("程序正在退出。")
            state = self._read()
            destination = self._path("packages", plugin_id)
            if plugin_id in state["plugins"] or destination.exists():
                raise PluginError("相同 ID 已安装，请使用市场升级动作，或卸载后安装。")
            if len(state["plugins"]) >= MAX_PLUGINS:
                raise PluginError("最多安装 16 个插件。")
            self._path("packages").mkdir(parents=True, exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix=".install-", dir=self._path("packages")))
            moved = False
            try:
                self._write_package(stage, files)
                os.replace(stage, destination)
                moved = True
                record = {"id": plugin_id, "manifest": manifest, "digest": digest,
                          "source": source_label or str(Path(source).absolute()),
                          "enabled": False, "trustPolicy": "ask", "tools": [], "python": "", "error": "",
                          "skillFiles": discover_skill_files(manifest, files),
                          "generation": uuid.uuid4().hex}
                if market_source is not None:
                    record["marketSource"] = market_source
                state["plugins"][plugin_id] = record
                self._write(state)
            except Exception:
                self._remove_package(destination if moved else stage)
                raise
        _invalidate()
        return copy.deepcopy(record)

    def preview_local_upgrade(self, plugin_id: str, new_source: Path) -> dict:
        manifest, files, digest = inspect_package(new_source)
        with self._lock:
            self._require_available(plugin_id)
            old = self._record(self._read(), plugin_id)
            if old.get("devLink") or manifest["id"] != plugin_id:
                raise PluginError("请选择同一已安装插件的替换包。")
            if manifest["version"] == old["manifest"]["version"]:
                raise PluginError("该版本已安装，请选择不同的版本。")
            before, previous_files, previous_digest = inspect_package(self._path("packages", plugin_id))
            if previous_digest != old["digest"]:
                raise PluginRevisionConflict("已安装文件发生变化，请检查插件后再升级。")
        def changed_keys(left, right):
            return sorted(key for key in left.keys() | right.keys() if left.get(key) != right.get(key))

        def fields(package):
            return {field["key"]: field for field in package.get("configSchema", [])}

        old_skills = discover_skill_files(before, previous_files)
        new_skills = discover_skill_files(manifest, files)
        return {
            "id": plugin_id, "generation": old["generation"], "digest": digest,
            "previousVersion": before["version"], "version": manifest["version"],
            "permissionsBefore": before["permissions"], "permissionsAfter": manifest["permissions"],
            "subscriptionsBefore": before.get("eventSubscriptions", []),
            "subscriptionsAfter": manifest.get("eventSubscriptions", []),
            "runtimeBefore": before["runtime"]["kind"], "runtimeAfter": manifest["runtime"]["kind"],
            "runtimeFields": changed_keys(before["runtime"], manifest["runtime"]),
            "configFields": changed_keys(fields(before), fields(manifest)),
            "skillFiles": changed_keys({p: previous_files[p] for p in old_skills}, {p: files[p] for p in new_skills}),
            "skillMetadataChanged": before.get("skills") != manifest.get("skills"),
            "toolStatus": "pending_enable",
        }

    def upgrade(self, plugin_id: str, new_source: Path, *, expected_generation: str,
                expected_digest: str | None = None,
                source_label: str | None = None, market_source: str | None = None,
                should_stop=lambda: False) -> dict:
        """Commit an inspected replacement after draining this plugin's calls."""
        manifest, files, digest = inspect_package(new_source)
        if expected_digest is not None and digest != expected_digest:
            raise PluginRevisionConflict("新包内容已变化，请重新预览。")
        if manifest["id"] != plugin_id:
            raise PluginError("新包的插件 ID 与已安装插件不符。")

        def check_cancelled():
            if should_stop():
                raise PluginUpgradeCancelled("插件升级已取消。")
            if self._closed:
                raise PluginError("程序正在退出，插件升级未提交。")

        with self._lock:
            self._require_available(plugin_id)
            check_cancelled()
            old = self._record(self._read(), plugin_id)
            if not expected_generation or expected_generation != old["generation"]:
                raise PluginRevisionConflict("插件状态已变化，请刷新后重新选择版本。")
            if old.get("devLink"):
                raise PluginError("开发链接插件不能通过市场更新。")
            if manifest["version"] == old["manifest"]["version"]:
                raise PluginError("该版本已安装，请选择不同的版本。")
            destination = self._path("packages", plugin_id)
            stage = self._path("packages", f".upgrade-stage-{plugin_id}")
            backup = self._path("packages", f".upgrade-backup-{plugin_id}")
            if stage.exists() or backup.exists():
                raise PluginError("之前的升级临时目录尚未清理，请稍后重试。")
            self._upgrading.add(plugin_id)

        runner = None
        try:
            _invalidate()
            stage.mkdir()
            self._write_package(stage, files)
            deadline = time.monotonic() + UPGRADE_DRAIN_TIMEOUT
            with self._operations:
                while plugin_id in self._active:
                    check_cancelled()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise PluginError("等待插件在途操作结束超时，升级未提交。")
                    self._operations.wait(min(0.1, remaining))
                check_cancelled()
                current = self._record(self._read(), plugin_id)
                if current["generation"] != old["generation"]:
                    raise PluginRevisionConflict("插件状态已变化，请刷新后重试升级。")
                self._stop_plugin_locked(plugin_id)
                old_manifest_disk, old_files_disk, _ = inspect_package(destination)
                self._verify_manifest_package(current, package=destination)
                old_skills_hash = skills_digest(old_manifest_disk, old_files_disk)

            candidate = dict(old, manifest=manifest, digest=digest, enabled=False,
                             tools=[], error="", skillFiles=discover_skill_files(manifest, files),
                             generation=uuid.uuid4().hex)
            if source_label is not None:
                candidate["source"] = source_label
            if market_source is not None:
                candidate["marketSource"] = market_source
            previous_market = old.get("marketSource")
            changed_market = previous_market is not None and market_source != previous_market
            changed_download = source_label is not None and not _same_package_source(old.get("source", ""), source_label)
            changes = {
                "permissionsChanged": manifest["permissions"] != old["manifest"]["permissions"],
                "subscriptionsChanged": (
                    set(manifest.get("eventSubscriptions", ())) != set(old["manifest"].get("eventSubscriptions", ()))
                ),
                "runtimeChanged": manifest["runtime"] != old["manifest"]["runtime"],
                "configSchemaChanged": manifest.get("configSchema", []) != old["manifest"].get("configSchema", []),
                "skillsChanged": skills_digest(manifest, files) != old_skills_hash,
                "sourceChanged": changed_market or changed_download,
                "isolationChanged": False,
                "tools": None,
            }
            review = expected_digest is not None or any(changes.values())
            if old["enabled"] and not review:
                launch, _ = self._launch_settings(candidate, old["python"])
                changes["isolationChanged"] = _isolation_record(launch) != (old.get("isolation") or {"mode": "trusted"})
                review = changes["isolationChanged"]
                if not review:
                    with self._lock:
                        check_cancelled()
                        runner = self._reserve(plugin_id, self._runner(candidate), for_upgrade=True)
                    try:
                        tools = self._discover_tools(
                            candidate, runner, launch, old["python"], package=stage,
                            should_stop=lambda: should_stop() or self._closed,
                        )
                    except PluginError:
                        check_cancelled()
                        raise
                    # The list order can affect what the model sees, but has
                    # no bearing on which concrete tools are authorized.
                    changes["tools"] = _tool_changes(old["tools"], tools)
                    review = any(changes["tools"].values())
                    candidate.update(tools=tools, enabled=not review,
                                     isolation=_isolation_record(launch))
            if review:
                candidate["error"] = "插件版本发生变化，请查看权限与设置后重新确认启用。"

            with self._lock:
                check_cancelled()
                state = self._read()
                current = self._record(state, plugin_id)
                if current["generation"] != old["generation"]:
                    raise PluginRevisionConflict("插件状态已变化，请刷新后重试升级。")
                if candidate["enabled"]:
                    launch, _ = self._launch_settings(candidate, old["python"])
                    if candidate["isolation"] != _isolation_record(launch):
                        changes["isolationChanged"] = review = True
                        candidate.update(enabled=False, error="受限运行方式发生变化，请重新确认启用。")
                    else:
                        self._check_tool_limit(state, plugin_id, candidate["tools"])
                self._verify_manifest_package(candidate, package=stage)
                self._verify_manifest_package(current, package=destination)
                # Committed state is the recovery record across both renames.
                # No call can cross the swap while this plugin is reserved.
                check_cancelled()
                replace_file(destination, backup)
                try:
                    replace_file(stage, destination)
                    state["plugins"][plugin_id] = candidate
                    self._write(state)
                except Exception:
                    self._recover_upgrade(self._record(self._read(), plugin_id))
                    raise
                self._discard_upgrade_dir(backup)
            return {
                "id": plugin_id, "previousVersion": old["manifest"]["version"],
                "version": manifest["version"], "generation": candidate["generation"],
                "enabled": candidate["enabled"], "requiresConfirmation": review, "changes": changes,
            }
        except Exception as exc:
            if isinstance(exc, OSError):
                raise PluginError("插件文件暂时无法替换，升级未提交。") from exc
            raise
        finally:
            # Preserve the pending replacement as well as the backup if an
            # interrupted rollback still needs to be recovered on the next read.
            try:
                if not backup.exists():
                    self._discard_upgrade_dir(stage)
            finally:
                with self._operations:
                    if runner is not None:
                        self._release(plugin_id, runner)
                    self._upgrading.remove(plugin_id)
                    self._operations.notify_all()
                _invalidate()

    def install_mcp_servers(self, raw_json: str, *, source_label: str = "mcpServers JSON") -> list[dict]:
        """Import one or more servers from standard ``mcpServers`` JSON (disabled by default)."""
        manifests = parse_mcp_servers_json(raw_json)
        installed: list[dict] = []
        created_dirs: list[Path] = []
        with self._lock:
            if self._closed:
                raise PluginError("程序正在退出。")
            state = self._read()
            if len(state["plugins"]) + len(manifests) > MAX_PLUGINS:
                raise PluginError(f"最多安装 {MAX_PLUGINS} 个插件。")
            for manifest in manifests:
                pid = manifest["id"]
                destination = self._path("packages", pid)
                if pid in state["plugins"] or destination.exists():
                    raise PluginError(f"插件 ID「{pid}」已安装；请先停用并卸载旧版或改名后导入。")
            self._path("packages").mkdir(parents=True, exist_ok=True)
            try:
                for manifest in manifests:
                    pid = manifest["id"]
                    destination = self._path("packages", pid)
                    stage = Path(tempfile.mkdtemp(prefix=".install-", dir=self._path("packages")))
                    moved = False
                    try:
                        (stage / "plugin.json").write_bytes(
                            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
                        )
                        verified_manifest, _, digest = inspect_package(stage)
                        os.replace(stage, destination)
                        moved = True
                        created_dirs.append(destination)
                    except Exception:
                        if not moved:
                            self._remove_package(stage)
                        raise
                    record = {
                        "id": pid,
                        "manifest": verified_manifest,
                        "digest": digest,
                        "source": source_label,
                        "enabled": False,
                        "trustPolicy": "ask",
                        "tools": [],
                        "python": "",
                        "error": "",
                        "generation": uuid.uuid4().hex,
                    }
                    state["plugins"][pid] = record
                    installed.append(record)
                self._write(state)
            except Exception:
                for path in created_dirs:
                    if path.exists():
                        self._remove_package(path)
                raise
        _invalidate()
        return copy.deepcopy(installed)

    def _stop_plugin_locked(self, plugin_id: str, *, cancel_active: bool = False) -> None:
        runner = self._active.get(plugin_id) if cancel_active else None
        pooled = self._pool.get(plugin_id)
        if runner is not None:
            runner.cancel()
        if pooled is not None:
            session = pooled[1]
            if session is not runner:
                session.close()
            self._pool.pop(plugin_id)

    def _evict_idle_locked(self) -> None:
        for pid, (_gen, session) in list(self._pool.items()):
            if pid in self._active or pid in self._upgrading:
                continue
            if not session.is_alive() or session.is_idle(self._pool_idle_ttl):
                self._stop_plugin_locked(pid)

    def _require_available(self, plugin_id: str) -> None:
        if self._closed:
            raise PluginError("程序正在退出。")
        if plugin_id in self._upgrading:
            raise PluginError("该插件正在更新，请等待升级完成。")

    def _reserve(self, plugin_id, runner=None, *, for_upgrade=False):
        if not for_upgrade:
            self._require_available(plugin_id)
        if plugin_id in self._active:
            raise PluginError("该插件有操作正在执行，请等待完成。")
        if len(self._active) >= MAX_CONCURRENT:
            raise PluginError("插件并发已达上限，请稍后手动重试。")
        runner = runner if runner is not None else MCPProcess()
        self._active[plugin_id] = runner
        return runner

    def _release(self, plugin_id, runner) -> None:
        with self._operations:
            if self._active.get(plugin_id) is runner:
                self._active.pop(plugin_id)
                self._operations.notify_all()

    def _package_dir(self, record: dict) -> Path:
        if record.get("devLink"):
            dev_path = Path(str(record.get("devPath") or ""))
            if not dev_path.is_absolute() or not dev_path.is_dir():
                raise PluginError("开发模式链接的插件目录不存在，请检查源路径或移除链接。")
            reject_link(dev_path)
            return dev_path
        return self._path("packages", record["id"])

    def link_dev(self, source: Path) -> dict:
        """Link a local source directory in dev mode without copying package files."""
        source_dir = Path(source).absolute()
        if not source_dir.exists():
            raise PluginError("插件源目录不存在。")
        reject_link(source_dir)
        if not source_dir.is_dir():
            raise PluginError("开发模式链接需要选择本地插件文件夹（不支持 ZIP）。")
        manifest, files, digest = inspect_package(source_dir)
        plugin_id = manifest["id"]
        with self._lock:
            if self._closed:
                raise PluginError("程序正在退出。")
            state = self._read()
            destination = self._path("packages", plugin_id)
            if plugin_id in state["plugins"] or destination.exists():
                raise PluginError("相同 ID 的插件已安装；请先停用并卸载后再以开发模式链接。")
            if len(state["plugins"]) >= MAX_PLUGINS:
                raise PluginError("最多安装 16 个插件。")
            record = {
                "id": plugin_id,
                "manifest": manifest,
                "digest": digest,
                "source": f"dev:{source_dir}",
                "devLink": True,
                "devPath": str(source_dir),
                "enabled": False,
                "trustPolicy": "ask",
                "tools": [],
                "python": "",
                "error": "",
                "skillFiles": discover_skill_files(manifest, files),
                "generation": uuid.uuid4().hex,
            }
            state["plugins"][plugin_id] = record
            self._write(state)
        _invalidate()
        return copy.deepcopy(record)

    def reload_dev(self, plugin_id: str, *, python: str = "", should_stop=lambda: False) -> dict:
        """Re-inspect a dev-linked folder, refresh digest/skills/tools, and drop stale keepAlive sessions."""
        runner = None
        with self._lock:
            self._require_available(plugin_id)
            state = self._read()
            record = self._record(state, plugin_id)
            if not record.get("devLink"):
                raise PluginError("只有开发模式链接的插件支持一键重载。")
            if plugin_id in self._active:
                raise PluginError("该插件有操作正在执行，请等待完成。")
            dev_dir = self._package_dir(record)
            manifest, files, digest = inspect_package(dev_dir)
            if manifest["id"] != plugin_id:
                raise PluginError("开发目录中的 plugin.json ID 与已链接插件不一致。")
            was_enabled = bool(record["enabled"])
            effective_python = python or record.get("python") or default_python()
            skill_files = discover_skill_files(manifest, files)
            generation = uuid.uuid4().hex
            self._stop_plugin_locked(plugin_id, cancel_active=True)
            # Reloading an event service must not transfer background consent to a new endpoint.
            has_events = bool(manifest.get("eventSubscriptions") or record["manifest"].get("eventSubscriptions"))
            review_events = has_events and manifest != record["manifest"]
            if not was_enabled or review_events:
                record.update(
                    manifest=manifest,
                    digest=digest,
                    skillFiles=skill_files,
                    tools=[],
                    enabled=False,
                    error="事件服务声明已变化，请重新确认启用。" if review_events else "",
                    generation=generation,
                )
                self._write(state)
                result = copy.deepcopy(record)
            else:
                candidate = dict(record, manifest=manifest, digest=digest, skillFiles=skill_files)
                launch, interpreter = self._launch_settings(candidate, effective_python)
                runner = self._reserve(plugin_id, self._runner(candidate))
                record.update(
                    manifest=manifest,
                    digest=digest,
                    skillFiles=skill_files,
                    enabled=False,
                    tools=[],
                    error="",
                    generation=generation,
                )
                try:
                    self._write(state)
                except Exception:
                    self._release(plugin_id, runner)
                    raise
                snapshot = copy.deepcopy(record)
                result = None
        _invalidate()
        if result is not None:
            return result
        try:
            tools = self._discover_tools(snapshot, runner, launch, effective_python, package=dev_dir,
                                         should_stop=lambda: should_stop() or self._closed)
            with self._lock:
                state = self._read()
                record = self._record(state, plugin_id)
                if self._closed or record["generation"] != generation:
                    raise PluginError("插件状态已变化，忽略迟到的重载结果。")
                self._check_tool_limit(state, plugin_id, tools)
                runtime = snapshot["manifest"]["runtime"]
                if runtime["kind"] == "http":
                    target_label = runtime["url"]
                elif interpreter is not None:
                    target_label = str(interpreter)
                else:
                    target_label = " ".join([runtime["command"], *runtime["args"]])
                record.update(
                    enabled=True,
                    tools=tools,
                    python=target_label,
                    error="",
                    isolation=_isolation_record(launch),
                )
                self._write(state)
                return copy.deepcopy(record)
        except Exception as exc:
            self._save_error(plugin_id, generation, exc, disable=True)
            raise
        finally:
            if runner is not None:
                self._release(plugin_id, runner)
            _invalidate()

    def _verify_manifest_package(self, record, *, package: Path) -> None:
        manifest, _, digest = inspect_package(package)
        if digest != record["digest"] or manifest != record["manifest"]:
            if record.get("devLink"):
                raise PluginError("开发模式插件文件已变化，请先点击“重载”以刷新授权。")
            raise PluginError("插件文件已变化，不能沿用旧授权；请卸载后重新安装。")

    def _launch_argv(self, record, *, package: Path) -> tuple[list[str], dict[str, str] | None, Path | None]:
        """Return the launch arguments for the exact bytes approved by the host."""
        self._verify_manifest_package(record, package=package)
        runtime = record["manifest"]["runtime"]
        kind = runtime.get("kind")
        if kind == "command-stdio":
            return [runtime["command"], *runtime.get("args", [])], dict(runtime.get("env") or {}), None
        if kind == "http":
            return [], None, None
        return [], None, package / runtime["entry"]

    def _runner(self, record):
        return MCPHttpClient() if record["manifest"]["runtime"]["kind"] == "http" else MCPProcess()

    def _launch_settings(self, record, python: str) -> tuple[dict, Path | None]:
        if record["manifest"]["runtime"]["kind"] != "python-stdio":
            return {"mode": "trusted"}, None
        launch = _launch_mode()
        if launch.get("interpreter") is not None:
            if record.get("devLink"):
                raise PluginError("开发模式链接的插件仅支持信任模式运行，不能在受限沙箱模式下启动。")
            return launch, launch["interpreter"]
        interpreter = Path(python)
        if not python or not interpreter.is_absolute() or not interpreter.is_file():
            raise PluginError("请选择已安装的 Python 解释器绝对路径；不会自动安装依赖。")
        if getattr(sys, "frozen", False) and interpreter.resolve() == Path(sys.executable).resolve():
            raise PluginError("打包版需要独立 Python 解释器，不能使用 PersonAI.exe。")
        return launch, interpreter

    def _discover_tools(self, record, runner, launch, python: str, *, package: Path,
                        should_stop=lambda: False) -> list[dict]:
        plugin_id = record["id"]
        runtime = record["manifest"]["runtime"]
        sandboxed = launch.get("interpreter")
        argv, fixed_env, entry = self._launch_argv(record, package=package)
        env_overrides, headers, secrets = self._config.resolve_runtime(
            plugin_id, record["manifest"], sandboxed=(sandboxed is not None)
        )
        merged_env = {**(fixed_env or {}), **env_overrides} or None
        event_service = bool(record["manifest"].get("eventSubscriptions"))
        discover = partial(_discover, secrets=secrets, allow_empty=event_service)
        options = {"timeout": DISCOVERY_TIMEOUT, "should_stop": should_stop}
        from personai.security.execution import plugin_launch_scope
        try:
            with plugin_launch_scope():
                if runtime["kind"] == "http":
                    if event_service:
                        options["require_events"] = True
                    return runner.run(runtime["url"], discover, headers=headers,
                                      transport=runtime.get("transport", "streamable-http"), **options)
                if sandboxed is not None:
                    return runner.run_sandboxed(sandboxed, entry, discover, **options)
                data = self._path("data", plugin_id)
                data.mkdir(parents=True, exist_ok=True)
                if entry is not None:
                    return runner.run(python, entry, data, discover, command_env=merged_env, **options)
                cmd_timeout = (
                    DISCOVERY_TIMEOUT
                    if DISCOVERY_TIMEOUT < 20.0
                    else max(DISCOVERY_TIMEOUT, COMMAND_DISCOVERY_TIMEOUT)
                )
                cmd_options = {**options, "timeout": cmd_timeout}
                return runner.run("", data / "-", data, discover, command=argv, command_env=merged_env, **cmd_options)
        except PluginError as exc:
            if secrets:
                raise PluginError(_scrub_secrets(str(exc), secrets)) from None
            raise
        except Exception:
            if secrets:
                raise PluginError("插件工具发现失败。") from None
            raise

    def _check_tool_limit(self, state: dict, plugin_id: str, tools: list[dict]) -> None:
        total = sum(len(r["tools"]) for k, r in state["plugins"].items()
                    if k != plugin_id and r["enabled"])
        if total + len(tools) > MAX_ACTIVE_TOOLS:
            raise PluginError("启用工具总数超过 48 项，请先停用不需要的插件。")

    def enable(self, plugin_id: str, *, trusted: bool, python: str,
               expected_digest: str) -> dict:
        if trusted is not True:
            raise PluginError("启用会运行本地程序或连接外部服务，必须先由用户确认信任。")
        with self._lock:
            self._require_available(plugin_id)
            state = self._read()
            record = self._record(state, plugin_id)
            if expected_digest != record["digest"]:
                raise PluginError("插件版本已变化，请重新查看后确认。")
            launch, interpreter = self._launch_settings(record, python)
            runner = self._reserve(plugin_id, self._runner(record))
            generation = uuid.uuid4().hex
            record.update(enabled=False, generation=generation, tools=[], error="")
            try:
                self._stop_plugin_locked(plugin_id)
                self._write(state)
            except Exception:
                self._release(plugin_id, runner)
                raise
            snapshot = copy.deepcopy(record)
        _invalidate()
        try:
            package = self._package_dir(snapshot)
            tools = self._discover_tools(snapshot, runner, launch, python, package=package)
            with self._lock:
                state = self._read()
                record = self._record(state, plugin_id)
                if self._closed or record["generation"] != generation:
                    raise PluginError("插件已停用，忽略迟到的启用结果。")
                self._check_tool_limit(state, plugin_id, tools)
                runtime = snapshot["manifest"]["runtime"]
                if runtime["kind"] == "http":
                    target_label = runtime["url"]
                elif interpreter is not None:
                    target_label = str(interpreter)
                else:
                    target_label = " ".join([runtime["command"], *runtime["args"]])
                record.update(enabled=True, tools=tools,
                              python=target_label, error="",
                              isolation=_isolation_record(launch))
                self._write(state)
                return copy.deepcopy(record)
        except Exception as exc:
            self._save_error(plugin_id, generation, exc, disable=True)
            raise
        finally:
            self._release(plugin_id, runner)
            _invalidate()

    def _save_error(self, plugin_id, generation, exc, *, disable=False):
        try:
            with self._lock:
                state = self._read()
                record = self._record(state, plugin_id)
                if record["generation"] == generation:
                    record["error"] = str(exc)[:500] if isinstance(exc, PluginError) else f"操作失败（{type(exc).__name__}）。"
                    if disable:
                        record["enabled"] = False
                    self._write(state)
        except (OSError, PluginError):
            pass  # Do not mask the original failure.

    def set_trust_policy(self, plugin_id: str, policy: str, *, expected_generation: str) -> dict:
        if policy not in TRUST_POLICIES:
            raise PluginError("无效的插件信任策略。")
        with self._lock:
            self._require_available(plugin_id)
            state = self._read()
            record = self._record(state, plugin_id)
            if not expected_generation or record["generation"] != expected_generation:
                raise PluginRevisionConflict("插件状态已经变化，请刷新后重新设置。")
            if record["trustPolicy"] == policy:
                return copy.deepcopy(record)
            record.update(trustPolicy=policy, generation=uuid.uuid4().hex)
            self._write(state)
            # Keep the reservation until the cancelled worker unwinds.
            self._stop_plugin_locked(plugin_id, cancel_active=True)
            snapshot = copy.deepcopy(record)
        _invalidate()
        return snapshot

    def disable(self, plugin_id: str) -> None:
        with self._lock:
            self._require_available(plugin_id)
            state = self._read()
            record = self._record(state, plugin_id)
            self._stop_plugin_locked(plugin_id, cancel_active=True)
            record.update(enabled=False, generation=uuid.uuid4().hex)
            self._write(state)
        _invalidate()

    def uninstall(self, plugin_id: str) -> None:
        with self._lock:
            self._require_available(plugin_id)
            state = self._read()
            record = self._record(state, plugin_id)
            if plugin_id in self._active:
                raise PluginError("该插件有操作正在执行，请等待完成后再卸载。")
            # Auto-stop/disable enabled plugins so uninstall succeeds in one click,
            # while still refusing to remove files under an active tool call.
            self._stop_plugin_locked(plugin_id, cancel_active=False)
            # Dev-linked plugins only remove the state entry and NEVER delete
            # the user's workspace source directory.
            if not record.get("devLink"):
                package = self._path("packages", plugin_id)
                if package.exists():
                    self._remove_package(package)
            del state["plugins"][plugin_id]
            self._write(state)
        _invalidate()

    def call(self, plugin_id, name, arguments, generation, should_stop=lambda: False):
        from ..tools.policy import load_tools_config
        from ..tools.types import ToolResult
        if not load_tools_config().enabled:
            raise PluginError("工具总开关已关闭。")
        if len(json.dumps(arguments, ensure_ascii=False, allow_nan=False)) > 64_000:
            raise PluginError("插件工具参数过大。")
        pooled_session: PersistentMCPSession | None = None
        with self._lock:
            self._require_available(plugin_id)
            state = self._read()
            record = self._record(state, plugin_id)
            if not record["enabled"] or record["generation"] != generation:
                raise PluginError("插件已停用或授权版本变化，旧调用不会执行。")
            if name not in {tool["name"] for tool in record["tools"]}:
                raise PluginError("插件工具未获启用。")
            if plugin_id in self._active:
                raise PluginError("该插件有操作正在执行，请等待完成。")
            self._evict_idle_locked()
            runtime = record["manifest"]["runtime"]
            is_http = runtime["kind"] == "http"
            use_keep_alive = bool(runtime.get("keepAlive")) and not is_http
            if use_keep_alive:
                existing_pool = self._pool.get(plugin_id)
                if existing_pool and existing_pool[0] == generation and existing_pool[1].is_alive():
                    pooled_session = existing_pool[1]
                elif existing_pool:
                    self._stop_plugin_locked(plugin_id)
            runner = self._reserve(plugin_id, pooled_session if pooled_session is not None else self._runner(record))
            snapshot = copy.deepcopy(record)
        injected_secrets: tuple[str, ...] = ()
        try:
            runtime = snapshot["manifest"]["runtime"]
            kind = runtime.get("kind")
            is_command = kind == "command-stdio"
            is_http = kind == "http"
            launch = {"mode": "trusted"} if (is_command or is_http) else _launch_mode()
            # Records written before 0008 have no isolation field; they were
            # enabled in trusted mode. A call may only run in the mode and with
            # the runtime its enable recorded; anything else needs a new enable.
            enabled_as = snapshot.get("isolation") or {"mode": "trusted"}
            if not is_command and not is_http and enabled_as != _isolation_record(launch):
                raise PluginError("插件运行方式或受限运行时已变化，旧授权失效；请停用后重新启用。")
            sandboxed = launch.get("interpreter")
            if snapshot.get("devLink") and sandboxed is not None:
                raise PluginError("开发模式链接的插件仅支持信任模式运行，不能在受限沙箱模式下启动。")
            argv, fixed_env, entry = self._launch_argv(snapshot, package=self._package_dir(snapshot))
            env_overrides, resolved_headers, injected_secrets = self._config.resolve_runtime(
                plugin_id, snapshot["manifest"], sandboxed=(sandboxed is not None)
            )
            merged_env = {**(fixed_env or {}), **env_overrides} or None
            if pooled_session is not None:
                # The live process can still have older values if a config
                # save only partly succeeded or a credential was edited externally.
                injected_secrets = tuple(dict.fromkeys(pooled_session.redact_values + injected_secrets))

            def invoke(rpc):
                tools = _discover(rpc, secrets=injected_secrets)
                if any(_tool_changes(snapshot["tools"], tools).values()):
                    raise PluginError("插件工具说明发生变化，请停用后重新确认启用。")
                # Disable/cancel may have happened while discovering.
                with self._lock:
                    current = self._record(self._read(), plugin_id)
                    if (not current["enabled"] or current["generation"] != generation
                            or self._closed or should_stop() or not load_tools_config().enabled):
                        raise PluginError("插件调用已取消，未发送新操作。")
                return rpc.request("tools/call", {"name": name, "arguments": arguments})

            from personai.security.execution import plugin_launch_scope
            with plugin_launch_scope():
                if is_http:
                    result = runner.run(
                        runtime["url"],
                        invoke,
                        headers=resolved_headers,
                        transport=runtime.get("transport", "streamable-http"),
                        timeout=CALL_TIMEOUT,
                        should_stop=should_stop,
                    )
                elif sandboxed is not None:
                    result = runner.run_sandboxed(sandboxed, entry, invoke,
                                                  timeout=CALL_TIMEOUT, should_stop=should_stop)
                elif bool(runtime.get("keepAlive")):
                    data = self._path("data", plugin_id)
                    data.mkdir(parents=True, exist_ok=True)
                    if pooled_session is None:
                        pooled_session = PersistentMCPSession(
                            python=snapshot["python"] if entry is not None else "",
                            entry=entry,
                            data_dir=data,
                            command=argv if entry is None else None,
                            command_env=merged_env,
                            redact_values=injected_secrets,
                        )
                        with self._lock:
                            current = self._record(self._read(), plugin_id)
                            if (self._closed or not current["enabled"]
                                    or current["generation"] != generation or should_stop()):
                                pooled_session.close()
                                raise PluginError("插件授权已变化或调用已取消，未启动连接。")
                            runner = pooled_session
                            self._active[plugin_id] = pooled_session
                            self._pool[plugin_id] = (generation, pooled_session)
                    result = pooled_session.run(invoke, timeout=CALL_TIMEOUT, should_stop=should_stop)
                else:
                    data = self._path("data", plugin_id)
                    data.mkdir(parents=True, exist_ok=True)
                    if entry is not None:
                        result = runner.run(snapshot["python"], entry, data, invoke,
                                            timeout=CALL_TIMEOUT, should_stop=should_stop,
                                            command_env=merged_env)
                    else:
                        result = runner.run("", data / "-", data, invoke,
                                            timeout=CALL_TIMEOUT, should_stop=should_stop,
                                            command=argv, command_env=merged_env)
            text = _scrub_secrets(_extract_content_text(result), injected_secrets)
            if result.get("isError"):
                self._save_error(plugin_id, generation, PluginError("插件工具报告执行失败。"))
                return ToolResult(ok=False, content="", error=text)
            self._save_error(plugin_id, generation, PluginError(""))
            return ToolResult(ok=True, content=text)  # Never trust plugin-supplied artifact paths.
        except Exception as exc:
            if pooled_session is not None and not pooled_session.is_alive():
                with self._lock:
                    if self._pool.get(plugin_id) == (generation, pooled_session):
                        self._pool.pop(plugin_id, None)
            if injected_secrets:
                message = (_scrub_secrets(str(exc), injected_secrets) if isinstance(exc, PluginError)
                           else "插件执行失败。")
                exc = PluginError(message)
            self._save_error(plugin_id, generation, exc)
            raise exc from None
        finally:
            self._release(plugin_id, runner)

    def _deliver_event(self, plugin_id: str, generation: str, event: dict) -> str:
        with self._lock:
            record = self._record(self._read(), plugin_id)
            manifest = record["manifest"]
            if (not record["enabled"] or record["generation"] != generation
                    or event["type"] not in manifest.get("eventSubscriptions", ())):
                raise PluginError("后台订阅授权已变化。")
            runner = self._reserve(plugin_id, MCPHttpClient())
        try:
            self._verify_manifest_package(record, package=self._package_dir(record))
            _, headers, secrets = self._config.resolve_runtime(plugin_id, manifest)

            def deliver(rpc):
                with self._lock:
                    current = self._record(self._read(), plugin_id)
                    if self._closed or not current["enabled"] or current["generation"] != generation:
                        raise PluginError("事件投递已取消。")
                result = rpc.request("org.personai/events/handle", event)
                message = result.get("statusText")
                if not isinstance(message, str) or not message.strip() or len(message) > 160:
                    raise PluginError("事件回执需要 1 至 160 字的状态文本。")
                return _scrub_secrets(message.strip(), (*secrets, *headers.values()))

            runtime = manifest["runtime"]
            return runner.run(runtime["url"], deliver, headers=headers, require_events=True,
                              transport=runtime.get("transport", "streamable-http"), timeout=8.0)
        finally:
            self._release(plugin_id, runner)

    def register_tools(self, registry):
        from ..tools.policy_engine import register_managed_plugin_tool
        from ..tools.types import ToolSpec
        for record in self.list_plugins():
            if not record.get("enabled") or record["upgrading"]:
                continue
            is_http = record["manifest"]["runtime"].get("kind") == "http"
            prefix = "远程 MCP" if is_http else "本地插件"
            caps = ToolCapabilities(network=True, process=not is_http)
            for tool in record.get("tools", []):
                def invoke(args, should_stop=lambda: False, pid=record["id"],
                           name=tool["name"], generation=record["generation"]):
                    return self.call(pid, name, args, generation, should_stop)
                confirm, risk = _tool_policy(record["trustPolicy"], tool)
                spec = ToolSpec(capabilities=caps,
                    name=_tool_name(record["id"], tool["name"]),
                    description=f"[{prefix} {record['manifest']['name']}] {tool['description']}",
                    parameters=tool["inputSchema"], handler=invoke, cancellable_handler=invoke,
                    requires_confirmation=confirm, risk=risk, strong_confirmation=confirm,
                    untrusted_output=True, remote_guest_allowed=False,
                    display_name=f"{prefix}「{record['manifest']['name']}」的工具 {tool['name']}",
                )
                if not is_http:
                    register_managed_plugin_tool(spec)
                registry.register(spec)

    def shutdown(self):
        with self._operations:
            self._closed = True
            event_worker = self._events.stop()
            self._operations.notify_all()
            runners = list(self._active.values())
            pooled = [session for _gen, session in self._pool.values()]
            self._pool.clear()
        for runner in runners:
            runner.cancel()
        for session in pooled:
            session.close()
        if event_worker is not None:
            event_worker.join(timeout=9.0)


_managers: dict[str, PluginManager] = {}
_managers_lock = threading.Lock()


def get_plugin_manager() -> PluginManager:
    root = (get_personai_dir() / "plugins").absolute()
    with _managers_lock:
        key = str(root)
        if key not in _managers:
            _managers[key] = PluginManager(root)
        return _managers[key]


def shutdown_plugins():
    with _managers_lock:
        managers = list(_managers.values())
    for manager in managers:
        manager.shutdown()

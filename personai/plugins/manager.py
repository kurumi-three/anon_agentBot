"""Plugin installation, explicit trust, cached tool discovery and lifecycle.

Only trusted Python MCP packages are supported. Declarations are NOT an OS
sandbox. All plugin tool invocations require confirmation in the host.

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
import uuid
from pathlib import Path

from ..config import atomic_write_json, get_personai_dir
from . import bundled_runtime
from .package import ID_RE, PluginError, inspect_package, manifest_from, reject_link, safe_relative
from .stdio import MCPProcess

MAX_PLUGINS = 16
MAX_TOOLS = 8
MAX_ACTIVE_TOOLS = 48
MAX_CONCURRENT = 2
DISCOVERY_TIMEOUT = 20.0
CALL_TIMEOUT = 45.0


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


def _discover(rpc) -> list[dict]:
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
            if len(json.dumps(schema, ensure_ascii=False, allow_nan=False)) > 8000:
                raise PluginError("插件工具参数格式过大。")
            # Ignore plugin claims of low risk / readOnlyHint. Host decides.
            tools.append({"name": name, "description": description[:600], "inputSchema": schema})
            names.add(name)
        next_cursor = reply.get("nextCursor")
        if not next_cursor:
            if not tools:
                raise PluginError("插件没有提供可调用的工具。")
            return tools
        if not isinstance(next_cursor, str) or len(next_cursor) > 1000 or next_cursor == cursor:
            raise PluginError("无效的插件工具分页。")
        cursor = next_cursor
    raise PluginError("插件工具分页过多。")


class PluginManager:
    def __init__(self, root: Path | None = None):
        self.root = Path(root or (get_personai_dir() / "plugins")).absolute()
        self._lock = threading.RLock()
        self._active: dict[str, MCPProcess] = {}
        self._closed = False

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
                manifest = record.get("manifest")
                if not isinstance(manifest, dict) or not isinstance(manifest.get("runtime"), dict):
                    raise ValueError("invalid manifest")
                runtime = manifest["runtime"]
                if runtime.get("kind") == "command-stdio":
                    # 外部命令型：重新走完整清单校验（command/args/env）。
                    manifest_from({"plugin.json": json.dumps(manifest).encode()})
                else:
                    entry = safe_relative(runtime.get("entry"))
                    manifest_from({"plugin.json": json.dumps(manifest).encode(), entry: b""})
                if manifest["id"] != plugin_id:
                    raise ValueError("manifest identity mismatch")
                isolation = record.get("isolation")
                if isolation is not None and isolation != {"mode": "trusted"} and not (
                        isinstance(isolation, dict) and set(isolation) == {"mode", "runtime", "fingerprint"}
                        and isolation["mode"] == "sandboxed" and isinstance(isolation["runtime"], str)
                        and isinstance(isolation["fingerprint"], str)
                        and re.fullmatch(r"[a-f0-9]{64}", isolation["fingerprint"])):
                    raise ValueError("invalid isolation")
                tools = record.get("tools")
                if not isinstance(tools, list) or len(tools) > MAX_TOOLS or (record["enabled"] and not tools):
                    raise ValueError("invalid tools")
                names = set()
                for tool in tools:
                    if (not isinstance(tool, dict) or not isinstance(tool.get("name"), str)
                            or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", tool["name"])
                            or tool["name"] in names or not isinstance(tool.get("description"), str)
                            or not isinstance(tool.get("inputSchema"), dict)
                            or tool["inputSchema"].get("type") != "object"):
                        raise ValueError("invalid tool")
                    names.add(tool["name"])
            return state
        except (ValueError, KeyError, TypeError, AttributeError, OSError, PluginError) as exc:
            raise PluginError("插件状态文件损坏，已停止加载；请勿直接删除个人插件数据。") from exc

    def _write(self, state):
        if len(json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")) > 1_000_000:
            raise PluginError("插件状态缓存过大，请先卸载不需要的插件。")
        self._path().mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._path("state.json"), state)

    def list_plugins(self) -> list[dict]:
        with self._lock:
            state = self._read()
            rows = []
            for key, value in sorted(state["plugins"].items()):
                row = copy.deepcopy(value)
                row["busy"] = key in self._active
                rows.append(row)
            return rows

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

    def install(self, source: Path, *, source_label: str | None = None) -> dict:
        manifest, files, digest = inspect_package(source)
        plugin_id = manifest["id"]
        with self._lock:
            if self._closed:
                raise PluginError("程序正在退出。")
            state = self._read()
            destination = self._path("packages", plugin_id)
            if plugin_id in state["plugins"] or destination.exists():
                raise PluginError("相同 ID 已安装；第一版不覆盖更新，请停用并卸载旧版后安装。")
            if len(state["plugins"]) >= MAX_PLUGINS:
                raise PluginError("最多安装 16 个插件。")
            self._path("packages").mkdir(parents=True, exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix=".install-", dir=self._path("packages")))
            moved = False
            try:
                for name, content in files.items():
                    target = stage / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
                os.replace(stage, destination)
                moved = True
                record = {"id": plugin_id, "manifest": manifest, "digest": digest,
                          "source": source_label or str(Path(source).absolute()),
                          "enabled": False, "tools": [], "python": "", "error": "",
                          "generation": uuid.uuid4().hex}
                state["plugins"][plugin_id] = record
                self._write(state)
            except Exception:
                self._remove_package(destination if moved else stage)
                raise
        _invalidate()
        return copy.deepcopy(record)

    def _reserve(self, plugin_id):
        if self._closed:
            raise PluginError("程序正在退出。")
        if plugin_id in self._active:
            raise PluginError("该插件有操作正在执行，请等待完成。")
        if len(self._active) >= MAX_CONCURRENT:
            raise PluginError("插件并发已达上限，请稍后手动重试。")
        runner = MCPProcess()
        self._active[plugin_id] = runner
        return runner

    def _verified_entry(self, record) -> Path:
        package = self._path("packages", record["id"])
        manifest, _, digest = inspect_package(package)
        if digest != record["digest"] or manifest != record["manifest"]:
            raise PluginError("插件文件已变化，不能沿用旧授权；请卸载后重新安装。")
        return self._path("packages", record["id"], manifest["runtime"]["entry"])

    def _verify_command_runtime(self, record) -> None:
        """command 型插件被篡改的防线：包内容变化必须反映在 digest 上。"""
        package = self._path("packages", record["id"])
        manifest, _, digest = inspect_package(package)
        if digest != record["digest"] or manifest != record["manifest"]:
            raise PluginError("插件文件已变化，不能沿用旧授权；请卸载后重新安装。")

    def _launch_argv(self, record, python: str) -> tuple[list[str], dict[str, str] | None, Path | None]:
        """按运行时类型返回 (argv, 固定环境变量, python 入口或 None)。"""
        runtime = record["manifest"]["runtime"]
        if runtime.get("kind") == "command-stdio":
            self._verify_command_runtime(record)
            argv = [runtime["command"], *runtime.get("args", [])]
            return argv, dict(runtime.get("env") or {}), None
        entry = self._verified_entry(record)
        return [], None, entry

    def enable(self, plugin_id: str, *, trusted: bool, python: str,
               expected_digest: str) -> dict:
        if trusted is not True:
            raise PluginError("启用会运行本地程序，必须先由用户确认信任。")
        with self._lock:
            state = self._read()
            record = self._record(state, plugin_id)
            if expected_digest != record["digest"]:
                raise PluginError("插件版本已变化，请重新查看后确认。")
            is_command = record["manifest"]["runtime"].get("kind") == "command-stdio"
            launch = {"mode": "trusted"} if is_command else _launch_mode()
            sandboxed = launch.get("interpreter")
            if sandboxed is not None:
                # The host-configured runtime replaces the user-chosen interpreter.
                interpreter = sandboxed
            elif not is_command:
                interpreter = Path(python)
                if not python or not interpreter.is_absolute() or not interpreter.is_file():
                    raise PluginError("请选择已安装的 Python 解释器绝对路径；不会自动安装依赖。")
                if getattr(sys, "frozen", False) and interpreter.resolve() == Path(sys.executable).resolve():
                    raise PluginError("打包版需要独立 Python 解释器，不能使用 PersonAI.exe。")
            else:
                # command 型的 "python" 字段存命令行字符串，仅作展示与重放校验。
                interpreter = None
            runner = self._reserve(plugin_id)
            generation = uuid.uuid4().hex
            record.update(enabled=False, generation=generation, tools=[], error="")
            try:
                self._write(state)
            except Exception:
                self._active.pop(plugin_id, None)
                raise
            snapshot = copy.deepcopy(record)
        _invalidate()
        try:
            argv, fixed_env, entry = self._launch_argv(snapshot, python)
            if sandboxed is not None:
                tools = runner.run_sandboxed(sandboxed, entry, _discover, timeout=DISCOVERY_TIMEOUT)
            elif entry is not None:
                data = self._path("data", plugin_id)
                data.mkdir(parents=True, exist_ok=True)
                tools = runner.run(python, entry, data, _discover, timeout=DISCOVERY_TIMEOUT)
            else:
                data = self._path("data", plugin_id)
                data.mkdir(parents=True, exist_ok=True)
                tools = runner.run("", data / "-", data, _discover, timeout=DISCOVERY_TIMEOUT,
                                   command=argv, command_env=fixed_env)
            with self._lock:
                state = self._read()
                record = self._record(state, plugin_id)
                if self._closed or record["generation"] != generation:
                    raise PluginError("插件已停用，忽略迟到的启用结果。")
                total = sum(len(r.get("tools", [])) for k, r in state["plugins"].items()
                            if k != plugin_id and r.get("enabled"))
                if total + len(tools) > MAX_ACTIVE_TOOLS:
                    raise PluginError("启用工具总数超过 48 项，请先停用不需要的插件。")
                record.update(enabled=True, tools=tools,
                              python=(str(interpreter) if interpreter else " ".join(argv)), error="",
                              isolation=_isolation_record(launch))
                self._write(state)
                return copy.deepcopy(record)
        except Exception as exc:
            self._save_error(plugin_id, generation, exc, disable=True)
            raise
        finally:
            with self._lock:
                self._active.pop(plugin_id, None)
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

    def disable(self, plugin_id: str) -> None:
        with self._lock:
            state = self._read()
            record = self._record(state, plugin_id)
            runner = self._active.get(plugin_id)
            if runner:
                runner.cancel()
            record.update(enabled=False, generation=uuid.uuid4().hex)
            self._write(state)
        _invalidate()

    def uninstall(self, plugin_id: str) -> None:
        with self._lock:
            state = self._read()
            record = self._record(state, plugin_id)
            if record["enabled"] or plugin_id in self._active:
                raise PluginError("请先停用插件，并等待在途操作结束后卸载。")
            # Only disabled packages can be removed. If state saving fails,
            # retry can remove the stale disabled entry. User data is kept.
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
        with self._lock:
            state = self._read()
            record = self._record(state, plugin_id)
            if not record["enabled"] or record["generation"] != generation:
                raise PluginError("插件已停用或授权版本变化，旧调用不会执行。")
            if name not in {tool["name"] for tool in record["tools"]}:
                raise PluginError("插件工具未获启用。")
            runner = self._reserve(plugin_id)
            snapshot = copy.deepcopy(record)
        try:
            is_command = snapshot["manifest"]["runtime"].get("kind") == "command-stdio"
            launch = {"mode": "trusted"} if is_command else _launch_mode()
            # Records written before 0008 have no isolation field; they were
            # enabled in trusted mode. A call may only run in the mode and with
            # the runtime its enable recorded; anything else needs a new enable.
            enabled_as = snapshot.get("isolation") or {"mode": "trusted"}
            if not is_command and enabled_as != _isolation_record(launch):
                raise PluginError("插件运行方式或受限运行时已变化，旧授权失效；请停用后重新启用。")
            sandboxed = launch.get("interpreter")
            argv, fixed_env, entry = self._launch_argv(snapshot, snapshot.get("python") or "")

            def invoke(rpc):
                if _discover(rpc) != snapshot["tools"]:
                    raise PluginError("插件工具说明发生变化，请停用后重新确认启用。")
                # Disable/cancel may have happened while discovering.
                with self._lock:
                    current = self._record(self._read(), plugin_id)
                    if (not current["enabled"] or current["generation"] != generation
                            or self._closed or should_stop() or not load_tools_config().enabled):
                        raise PluginError("插件调用已取消，未发送新操作。")
                return rpc.request("tools/call", {"name": name, "arguments": arguments})

            if sandboxed is not None:
                result = runner.run_sandboxed(sandboxed, entry, invoke,
                                              timeout=CALL_TIMEOUT, should_stop=should_stop)
            else:
                data = self._path("data", plugin_id)
                data.mkdir(parents=True, exist_ok=True)
                if entry is not None:
                    result = runner.run(snapshot["python"], entry, data, invoke,
                                        timeout=CALL_TIMEOUT, should_stop=should_stop)
                else:
                    result = runner.run("", data / "-", data, invoke,
                                        timeout=CALL_TIMEOUT, should_stop=should_stop,
                                        command=argv, command_env=fixed_env)
            content = result.get("content", [])
            if not isinstance(content, list) or len(content) > 32:
                raise PluginError("插件返回了无效的内容列表。")
            texts = []
            for item in content:
                if not isinstance(item, dict) or item.get("type") != "text" or not isinstance(item.get("text"), str):
                    raise PluginError("第一版只支持 MCP 文本结果，不自动读取资源、文件或图片。")
                texts.append(item["text"])
            text = "\n".join(texts)
            if not text.strip() or len(text) > 32_000:
                raise PluginError("插件结果为空或超过 32000 字符。")
            if result.get("isError"):
                self._save_error(plugin_id, generation, PluginError("插件工具报告执行失败。"))
                return ToolResult(ok=False, content="", error=text)
            self._save_error(plugin_id, generation, PluginError(""))
            return ToolResult(ok=True, content=text)  # Never trust plugin-supplied artifact paths.
        except Exception as exc:
            self._save_error(plugin_id, generation, exc)
            raise
        finally:
            with self._lock:
                self._active.pop(plugin_id, None)

    def register_tools(self, registry):
        from ..tools.types import ToolSpec
        for record in self.list_plugins():
            if not record.get("enabled"):
                continue
            for tool in record.get("tools", []):
                def invoke(args, should_stop=lambda: False, pid=record["id"],
                           name=tool["name"], generation=record["generation"]):
                    return self.call(pid, name, args, generation, should_stop)
                registry.register(ToolSpec(capabilities=ToolCapabilities(network=True, process=True),
                    name=_tool_name(record["id"], tool["name"]),
                    description=f"[本地插件 {record['manifest']['name']}] {tool['description']}",
                    parameters=tool["inputSchema"], handler=invoke, cancellable_handler=invoke,
                    requires_confirmation=True, risk="high", strong_confirmation=True,
                    untrusted_output=True,
                    display_name=f"本地插件「{record['manifest']['name']}」的工具 {tool['name']}",
                ))

    def shutdown(self):
        with self._lock:
            self._closed = True
            runners = list(self._active.values())
        for runner in runners:
            runner.cancel()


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

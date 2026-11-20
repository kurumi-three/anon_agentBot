"""Headless lifecycle for explicitly registered trusted plugins, not MCP loading."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import threading

from personai.common.event_bus import EventBus
from personai.common.log import get_logger
from personai.tools.hooks import BeforeToolCallHooks
from .context import PluginContext
from .contracts import PluginManifest, ServicePlugin
from .services import ServiceRegistry

_log = get_logger('plugins.host')


@dataclass
class _Entry:
    manifest: PluginManifest
    plugin: ServicePlugin
    enabled: Callable[[], bool]
    hook_tools: frozenset[str]
    context: PluginContext | None = None
    state: str = 'registered'
    error: str = ''


class PluginHost:
    """Serial lifecycle transitions; failed cleanup blocks activation replacement.

    This catalog accepts objects supplied by the application, never arbitrary
    plugin package imports. Start/stop run on the caller's thread, outside Qt.
    """

    def __init__(self, services: ServiceRegistry, events: EventBus, *, drain_timeout: float = 2.0):
        self.services = services
        self.tool_hooks = BeforeToolCallHooks()
        self._events = events
        self._operations = threading.RLock()
        self._lock = threading.RLock()
        self._entries: dict[str, _Entry] = {}
        self._closed = threading.Event()
        self._sealed = False
        self._drain_timeout = drain_timeout

    def register(self, manifest: PluginManifest, plugin: ServicePlugin,
                 *, enabled: Callable[[], bool] = lambda: True,
                 hook_tools: frozenset[str] = frozenset()) -> None:
        manifest.validate()
        if not callable(getattr(plugin, 'start', None)) or not callable(getattr(plugin, 'stop', None)):
            raise TypeError('插件须实现 start 和 stop 生命周期')
        with self._operations, self._lock:
            if self._closed.is_set() or self._sealed:
                raise RuntimeError('插件目录已封闭')
            if manifest.plugin_id in self._entries:
                raise ValueError('插件重复注册：' + manifest.plugin_id)
            self._entries[manifest.plugin_id] = _Entry(manifest, plugin, enabled, frozenset(hook_tools))

    def _order(self) -> list[str]:
        result, visiting, visited = [], set(), set()
        def visit(name: str) -> None:
            if name in visiting:
                raise ValueError('插件存在循环依赖：' + name)
            if name in visited:
                return
            visiting.add(name)
            entry = self._entries[name]
            for dependency in entry.manifest.dependencies:
                target = self._entries.get(dependency.plugin_id)
                if target is None or not dependency.accepts(target.manifest.version):
                    raise ValueError('插件依赖缺失或版本不匹配：' + dependency.plugin_id)
                visit(dependency.plugin_id)
            visiting.remove(name)
            visited.add(name)
            result.append(name)
        for name in sorted(self._entries):
            visit(name)
        return result

    def _set(self, entry: _Entry, state: str, error: str = '') -> None:
        with self._lock:
            entry.state, entry.error = state, error
        if error:
            # Do not copy exception messages, configuration values or credentials.
            _log.warning('插件 %s：%s (%s)', entry.manifest.plugin_id, state, error)

    def status(self, plugin_id: str) -> dict:
        with self._lock:
            entry = self._entries[plugin_id]
            return {'id': plugin_id, 'version': entry.manifest.version,
                    'apiVersion': entry.manifest.api_version, 'state': entry.state,
                    'error': entry.error, 'cleanupPending': entry.context is not None and entry.state == 'failed',
                    'closed': self._closed.is_set()}

    def _start(self, plugin_id: str) -> bool:
        entry = self._entries[plugin_id]
        if self._closed.is_set():
            return False
        if entry.state == 'running':
            return True
        if entry.context is not None:
            return False
        try:
            if not entry.enabled():
                self._set(entry, 'disabled')
                return False
            for dependency in entry.manifest.dependencies:
                if not self._start(dependency.plugin_id):
                    self._set(entry, 'failed', 'dependency_unavailable:' + dependency.plugin_id)
                    return False
            # A partially initialized plugin also receives stop, but only after
            # owned resources settle. Failed cleanup keeps plugin state alive.
            context = PluginContext(entry.manifest, self.services, self._events,
                drain_timeout=self._drain_timeout, finalize=lambda: entry.plugin.stop(context),
                tool_hooks=self.tool_hooks, hook_tools=entry.hook_tools)
            with self._lock:
                if self._closed.is_set():
                    return False
                entry.context = context
            self._set(entry, 'starting')
            if self._closed.is_set():
                self._stop(plugin_id)
                return False
            entry.plugin.start(context)
            if self._closed.is_set():
                self._stop(plugin_id)
                return False
            context.complete_activation()
            self._set(entry, 'running')
            return True
        except Exception as exc:
            error = 'start:' + type(exc).__name__
            if entry.context is not None:
                errors = entry.context.close()
                if errors:
                    error += ';cleanup:' + ','.join(errors)
                else:
                    with self._lock:
                        entry.context = None
            self._set(entry, 'failed', error)
            return False

    def start(self, plugin_id: str) -> bool:
        with self._operations:
            self._order()  # Validate the entire graph before any plugin runs.
            self._sealed = True
            return self._start(plugin_id)

    def start_all(self) -> dict[str, bool]:
        with self._operations:
            order = self._order()
            self._sealed = True
            return {name: self._start(name) for name in order}

    def _stop(self, plugin_id: str) -> bool:
        entry = self._entries[plugin_id]
        if entry.context is None:
            if entry.state != 'disabled':
                self._set(entry, 'stopped')
            return True
        dependents = [other.manifest.plugin_id for other in self._entries.values()
                      if other.context is not None and any(dep.plugin_id == plugin_id for dep in other.manifest.dependencies)]
        if dependents:
            # Keep a provider alive until consumers actually release their resources.
            self._set(entry, entry.state, 'dependents_active:' + ','.join(sorted(dependents)))
            return False
        self._set(entry, 'stopping')
        errors = entry.context.close()
        if errors:
            self._set(entry, 'failed', 'cleanup:' + ','.join(errors))
            return False
        with self._lock:
            entry.context = None
        self._set(entry, 'stopped')
        return True

    def stop(self, plugin_id: str) -> bool:
        with self._operations:
            return self._stop(plugin_id)

    def restart(self, plugin_id: str) -> bool:
        with self._operations:
            if self._closed.is_set() or not self._stop(plugin_id):
                return False
            return self.start(plugin_id)

    def shutdown(self, *, timeout: float = 5.0) -> bool:
        # Close admission before waiting for an in-flight start, including when
        # shutdown is requested before deferred desktop startup has fired.
        self._closed.set()
        with self._lock:
            for entry in self._entries.values():
                if entry.context is not None:
                    entry.context.begin_close()
        if not self._operations.acquire(timeout=max(0.0, timeout)):
            return False
        try:
            # Invalid catalogs have never started; shutdown must still be safe.
            order = self._order() if self._sealed else list(self._entries)
            results = [self._stop(name) for name in reversed(order)]
            return all(results)
        finally:
            self._operations.release()

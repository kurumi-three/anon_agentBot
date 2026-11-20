"""One activation's resource scope. Closing prevents late registrations."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
import threading
import time
from typing import TypeVar

from personai.common.event_bus import EventBus
from personai.tools.hooks import BeforeToolCall, BeforeToolCallHooks, HookUnavailable
from .contracts import PluginManifest
from .services import ServiceKey, ServiceRegistry

T = TypeVar('T')


class PluginContext:
    def __init__(self, manifest: PluginManifest, services: ServiceRegistry, events: EventBus,
                 *, drain_timeout: float = 2.0, finalize: Callable[[], object] | None = None,
                 tool_hooks: BeforeToolCallHooks | None = None, hook_tools: frozenset[str] = frozenset()):
        self.manifest = manifest
        self.cancelled = threading.Event()
        self._services, self._events = services, events
        self._condition = threading.Condition(threading.RLock())
        self._closing = False
        self._cleanup_lock = threading.Lock()
        self._callbacks = 0
        self._subscriptions: list[Callable[[], None]] = []
        self._callback_threads: dict[int, int] = {}
        self._resources: list[tuple[str, Callable[[], object]]] = []
        self._drain_timeout = drain_timeout
        self._finalize = finalize
        self._tool_hooks, self._hook_tools = tool_hooks, hook_tools
        self._hook_withdrawals: list[Callable[[], None]] = []
        self._activation_completed = False

    def _check_open(self) -> None:
        if self._closing:
            raise RuntimeError('插件已停止接收新资源')

    def require(self, key: ServiceKey[T]) -> T:
        with self._condition:
            self._check_open()
            if key.name not in self.manifest.requires_services:
                raise PermissionError('插件未声明服务依赖：' + key.name)
            owner = self._services.owner(key)
            if owner != 'host' and owner != self.manifest.plugin_id and owner not in {item.plugin_id for item in self.manifest.dependencies}:
                raise PermissionError('插件未声明提供方依赖：' + owner)
            return self._services.get(key)

    def own(self, name: str, close: Callable[[], object]) -> None:
        """Own a connection/task stopper; False or an exception retains it for retry.

        Stoppers must be bounded, idempotent and wait for their work to settle.
        This trusted in-process contract cannot forcibly kill Python code.
        """
        if not name or not callable(close):
            raise ValueError('资源必须提供名称和清理函数')
        with self._condition:
            self._check_open()
            self._resources.append((name, close))

    def provide(self, key: ServiceKey[T], value: T) -> None:
        with self._condition:
            self._check_open()
            if not key.name.startswith(self.manifest.plugin_id + '.'):
                raise PermissionError('插件只能注册自己命名空间中的服务')
            release = self._services.register(key, value, owner=self.manifest.plugin_id)
            self._resources.append(('service:' + key.name, release))

    def contribute_tools(self, register: Callable[[object], None]) -> None:
        """Add this plugin's tools to the default tool table (decision 0013).

        ``register(registry)`` is called on every rebuild of the table, so it
        reads current settings. Closing withdraws the contribution; a turn that
        still holds one of these tools is refused at execution from then on.
        """
        from personai.tools.registry import contribute_tools
        with self._condition:
            self._check_open()
            withdraw = contribute_tools(self.manifest.plugin_id, register)
            self._resources.append(('tools', withdraw))

    def contribute_channel(self, channel: object) -> None:
        """Register this plugin's conversation channel rules (decision 0013)
        until closing. Sessions of the channel are refused while it is absent."""
        from personai.channels.plugin_channels import register_channel
        with self._condition:
            self._check_open()
            release = register_channel(channel)
            self._resources.append(('channel:' + str(getattr(channel, 'name', '')), release))

    @contextmanager
    def _callback_scope(self, *, hook: bool = False):
        ident = threading.get_ident()
        with self._condition:
            accepted = not self._closing and (not hook or self._activation_completed)
            if accepted:
                self._callbacks += 1
                self._callback_threads[ident] = self._callback_threads.get(ident, 0) + 1
        try:
            yield accepted
        finally:
            if accepted:
                with self._condition:
                    self._callbacks -= 1
                    count = self._callback_threads[ident] - 1
                    if count:
                        self._callback_threads[ident] = count
                    else:
                        del self._callback_threads[ident]
                    self._condition.notify_all()

    def complete_activation(self) -> None:
        with self._condition:
            self._check_open()
            self._activation_completed = True

    def before_tool_call(self, tool: str, callback: BeforeToolCall) -> None:
        """Register one hook for a tool explicitly granted by the host."""
        if not callable(callback):
            raise TypeError('Hook 回调必须可调用')

        def guarded(value):
            with self._callback_scope(hook=True) as accepted:
                if not accepted:
                    raise HookUnavailable()
                return callback(value)

        with self._condition:
            self._check_open()
            if self._tool_hooks is None or tool not in self._hook_tools:
                raise PermissionError('宿主未授予此工具的 BeforeToolCall')
            self._hook_withdrawals.append(self._tool_hooks.register(self.manifest.plugin_id, tool, guarded))

    def subscribe(self, callback: Callable[[dict], None], *, event_types: set[str] | None = None) -> None:
        """Short synchronous observers only. Hook execution is a separate contract."""
        if not callable(callback):
            raise TypeError('订阅回调必须可调用')

        def guarded(event: dict) -> None:
            with self._callback_scope() as accepted:
                if accepted:
                    callback(deepcopy(event))

        with self._condition:
            self._check_open()
            release = self._events.subscribe(guarded, event_types=event_types)
            self._subscriptions.append(release)

    def publish(self, event_type: str, payload: dict | None = None) -> None:
        with self._condition:
            self._check_open()
            if not event_type.startswith(self.manifest.plugin_id + '.'):
                raise PermissionError('插件只能发布自己命名空间的事件')
        self._events.publish(event_type, deepcopy(payload or {}), source=self.manifest.plugin_id)

    def begin_close(self) -> None:
        with self._condition:
            self._closing = True
            self.cancelled.set()
            for withdraw in self._hook_withdrawals:
                withdraw()
            self._hook_withdrawals.clear()

    def close(self) -> tuple[str, ...]:
        # A concurrent close must not report success while another caller owns
        # the detached resources and is still waiting for their workers.
        if not self._cleanup_lock.acquire(blocking=False):
            return ('resources:cleanup_in_progress',)
        try:
            return self._close()
        finally:
            self._cleanup_lock.release()

    def _close(self) -> tuple[str, ...]:
        """Stop admission, detach callbacks, drain, then release owned resources."""
        self.begin_close()
        with self._condition:
            subscriptions, self._subscriptions = self._subscriptions, []
        for unsubscribe in subscriptions:
            unsubscribe()
        deadline = time.monotonic() + self._drain_timeout
        with self._condition:
            while self._callbacks:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or threading.get_ident() in self._callback_threads:
                    # Keep services alive while an accepted callback still uses them.
                    return ('plugin-callback:drain_incomplete',)
                self._condition.wait(remaining)
            resources, self._resources = self._resources, []
        failed, errors = [], []
        for name, close in reversed(resources):
            try:
                if close() is False:
                    raise RuntimeError('cleanup_incomplete')
            except Exception as exc:
                failed.append((name, close))
                errors.append(name + ':' + type(exc).__name__)
        with self._condition:
            self._resources.extend(reversed(failed))
        # Keep plugin-level state intact while any owned worker still uses it.
        # A failed finalizer is retained just like a failed resource stopper.
        if not errors and self._finalize is not None:
            try:
                if self._finalize() is False:
                    raise RuntimeError('cleanup_incomplete')
            except Exception as exc:
                errors.append('plugin-stop:' + type(exc).__name__)
            else:
                self._finalize = None
        return tuple(errors)

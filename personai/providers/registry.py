"""Protocol registration leases and cancellation of their in-flight requests."""
from __future__ import annotations
from contextlib import contextmanager
from dataclasses import dataclass, field
import threading
import time
from typing import Callable, Iterator
from .adapters import ProviderAdapter
from .provider_transport import RequestCancelled


class ProviderUnavailable(RuntimeError):
    pass


@dataclass(eq=False)
class _Binding:
    adapter: ProviderAdapter
    closing: bool = False


@dataclass(eq=False)
class ProviderRequest:
    binding: _Binding
    activation_stop: threading.Event
    external_stop: Callable[[], bool]
    thread_id: int = field(default_factory=threading.get_ident)
    cancelled: threading.Event = field(default_factory=threading.Event)

    @property
    def adapter(self) -> ProviderAdapter:
        return self.binding.adapter

    def provider_stopped(self) -> bool:
        return self.cancelled.is_set() or self.activation_stop.is_set()

    def should_stop(self) -> bool:
        return self.provider_stopped() or self.external_stop()

    def check_provider(self) -> None:
        if self.provider_stopped():
            raise RequestCancelled('模型服务已停止，本次请求已取消')


class ProviderRegistry:
    def __init__(self, *, drain_timeout: float = 2.0) -> None:
        self._condition = threading.Condition(threading.RLock())
        self._bindings: dict[str, _Binding] = {}
        self._active: set[ProviderRequest] = set()
        self._accepting = False
        self._activation_stop = threading.Event()
        self._drain_timeout = drain_timeout

    def register(self, adapter: ProviderAdapter) -> Callable[[], bool]:
        if not isinstance(adapter.protocol, str) or not adapter.protocol:
            raise ValueError('协议适配器必须提供协议标识')
        for name in ('build_request', 'headers', 'normalize_response', 'response_usage', 'decoder'):
            if not callable(getattr(adapter, name, None)):
                raise TypeError('协议适配器缺少方法：' + name)
        binding = _Binding(adapter)
        with self._condition:
            if adapter.protocol in self._bindings:
                raise ValueError('协议适配器已注册：' + adapter.protocol)
            self._bindings[adapter.protocol] = binding
        def release() -> bool:
            with self._condition:
                if self._bindings.get(adapter.protocol) is not binding:
                    return True
                binding.closing = True
                for request in self._active:
                    if request.binding is binding:
                        request.cancelled.set()
                if not self._drain(binding):
                    return False
                # Another cleanup may have drained the same binding while
                # Condition.wait released the lock. Never remove a replacement.
                if self._bindings.get(adapter.protocol) is binding:
                    del self._bindings[adapter.protocol]
                return True
        return release

    def activate(self, stop: threading.Event) -> None:
        with self._condition:
            if self._accepting or self._active or stop.is_set():
                raise RuntimeError('模型服务仍在运行或本次启用已取消')
            if not self._bindings or any(binding.closing for binding in self._bindings.values()):
                raise RuntimeError('模型协议未就绪')
            self._activation_stop = stop
            self._accepting = True

    @contextmanager
    def request(self, protocol: str, should_stop=None) -> Iterator[ProviderRequest]:
        with self._condition:
            binding = self._bindings.get(protocol)
            if not self._accepting or self._activation_stop.is_set():
                raise ProviderUnavailable('模型服务已停止，当前不能发起新请求')
            if binding is None or binding.closing:
                raise ProviderUnavailable('模型协议未启用：' + str(protocol))
            request = ProviderRequest(binding, self._activation_stop, should_stop or (lambda: False))
            self._active.add(request)
        try:
            yield request
        finally:
            with self._condition:
                self._active.discard(request)
                self._condition.notify_all()

    def _drain(self, binding: _Binding | None = None) -> bool:
        deadline = time.monotonic() + self._drain_timeout
        while True:
            active = [item for item in self._active if binding is None or item.binding is binding]
            if not active:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0 or any(item.thread_id == threading.get_ident() for item in active):
                return False
            self._condition.wait(remaining)

    def stop(self) -> bool:
        with self._condition:
            self._accepting = False
            self._activation_stop.set()
            for request in self._active:
                request.cancelled.set()
            return self._drain()

    def status(self) -> dict:
        with self._condition:
            return {'accepting': self._accepting and not self._activation_stop.is_set(),
                    'activeRequests': len(self._active),
                    'protocols': sorted(name for name, binding in self._bindings.items() if not binding.closing)}

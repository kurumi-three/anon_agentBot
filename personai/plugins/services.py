"""Host-owned, versioned service bindings with revocable registration leases."""
from __future__ import annotations

from dataclasses import dataclass
import threading
from typing import Callable, Generic, TypeVar, cast

T = TypeVar('T')


@dataclass(frozen=True)
class ServiceKey(Generic[T]):
    name: str
    version: int = 1

    def __post_init__(self) -> None:
        if not self.name or type(self.version) is not int or self.version < 1:
            raise ValueError('服务名称和版本无效')


@dataclass
class _Binding:
    owner: str
    value: object = None
    factory: Callable[[], object] | None = None
    resolving: bool = False


class ServiceRegistry:
    """Only the host owns this object; plugins receive scoped Context methods."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._bindings: dict[ServiceKey, _Binding] = {}

    def register(self, key: ServiceKey[T], value: T, *, owner: str) -> Callable[[], None]:
        return self._bind(key, _Binding(owner, value))

    def register_factory(self, key: ServiceKey[T], factory: Callable[[], T]) -> Callable[[], None]:
        # Lazy factories are host-only, so disabled plugins never construct AgentHost.
        return self._bind(key, _Binding('host', factory=factory))

    def _bind(self, key: ServiceKey, binding: _Binding) -> Callable[[], None]:
        with self._lock:
            if key in self._bindings:
                raise ValueError('服务已注册：' + key.name)
            self._bindings[key] = binding
        def release() -> None:
            with self._lock:
                if self._bindings.get(key) is binding:
                    del self._bindings[key]
        return release

    def get(self, key: ServiceKey[T]) -> T:
        with self._lock:
            binding = self._bindings.get(key)
            if binding is None:
                raise LookupError('服务未注册或版本不匹配：' + key.name)
            if binding.factory is not None:
                if binding.resolving:
                    raise RuntimeError('服务工厂存在循环依赖：' + key.name)
                binding.resolving = True
                try:
                    binding.value = binding.factory()
                    binding.factory = None
                finally:
                    binding.resolving = False
            return cast(T, binding.value)

    def owner(self, key: ServiceKey) -> str:
        with self._lock:
            binding = self._bindings.get(key)
            if binding is None:
                raise LookupError('服务未注册：' + key.name)
            return binding.owner

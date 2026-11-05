"""Versioned contracts for explicitly registered, trusted service plugins."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from .context import PluginContext

PLUGIN_API_VERSION = 1
_ID = re.compile(r"[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*\Z")


def version_tuple(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str) or not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", value):
        raise ValueError("插件版本须为三段数字，例如 1.0.0")
    return tuple(int(part) for part in value.split('.'))


@dataclass(frozen=True)
class PluginDependency:
    plugin_id: str
    minimum: str = '1.0.0'
    before: str | None = None

    def accepts(self, version: str) -> bool:
        actual = version_tuple(version)
        return actual >= version_tuple(self.minimum) and (self.before is None or actual < version_tuple(self.before))


@dataclass(frozen=True)
class PluginManifest:
    plugin_id: str
    version: str = '1.0.0'
    api_version: int = PLUGIN_API_VERSION
    dependencies: tuple[PluginDependency, ...] = ()
    # Host supplies these services explicitly; declarations do not grant tool permissions.
    requires_services: tuple[str, ...] = ()

    def validate(self) -> None:
        if not isinstance(self.plugin_id, str) or not _ID.fullmatch(self.plugin_id) or self.plugin_id == 'host' or self.plugin_id.startswith('host.'):
            raise ValueError('插件标识无效或使用了宿主保留命名空间')
        version_tuple(self.version)
        if type(self.api_version) is not int or self.api_version != PLUGIN_API_VERSION:
            raise ValueError('插件 API 版本不受支持')
        if not isinstance(self.dependencies, tuple) or not isinstance(self.requires_services, tuple):
            raise ValueError('插件依赖和服务需求须为不可变元组')
        ids = set()
        for dependency in self.dependencies:
            if not isinstance(dependency, PluginDependency) or not _ID.fullmatch(dependency.plugin_id):
                raise ValueError('插件依赖声明无效')
            if dependency.plugin_id == self.plugin_id or dependency.plugin_id in ids:
                raise ValueError('插件依赖重复或依赖自身')
            ids.add(dependency.plugin_id)
            version_tuple(dependency.minimum)
            if dependency.before is not None and version_tuple(dependency.before) <= version_tuple(dependency.minimum):
                raise ValueError('插件依赖版本区间为空')
        if len(set(self.requires_services)) != len(self.requires_services) or any(not isinstance(name, str) or not _ID.fullmatch(name) for name in self.requires_services):
            raise ValueError('服务依赖声明无效')


class ServicePlugin(Protocol):
    def start(self, context: PluginContext) -> None:
        """Register owned resources before starting work; return promptly."""
        ...

    def stop(self, context: PluginContext) -> None:
        """Stop plugin-specific work; context resources are always cleaned as well."""
        ...

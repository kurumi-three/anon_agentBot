"""Explicit trusted tool contracts. These are application gates, not OS isolation.

Every registration must declare a contract, including pure tools. Plugin manifests
cannot assert that arbitrary executable code is filesystem/network-free.
"""
from dataclasses import dataclass
from typing import Callable

DATA_CAPABILITIES = frozenset({
    'memory.read', 'memory.write', 'knowledge.read', 'knowledge.write',
    'learning.read', 'learning.write', 'delivery.read', 'delivery.write',
    'schedule.read', 'schedule.write', 'settings.write', 'perception.read',
    'system.read', 'qq.read', 'qq.send',
})


@dataclass(frozen=True)
class ToolCapabilities:
    filesystem: str = 'none'  # none | read | write | read-write
    data: tuple[str, ...] = ()  # Scoped application stores, not arbitrary paths.
    network: bool = False
    process: bool = False
    desktop: bool = False

    def validate(self):
        if self.filesystem not in ('none', 'read', 'write', 'read-write'):
            raise ValueError('Invalid filesystem capability')
        if not isinstance(self.data, tuple) or any(x not in DATA_CAPABILITIES for x in self.data):
            raise ValueError('Unknown application data capability')
        if any(type(x) is not bool for x in (self.network, self.process, self.desktop)):
            raise ValueError('Capability switches must be booleans')
        if self.process and not self.network:
            raise ValueError('Unisolated processes must declare network access')


# Targets are resolved by trusted code, never by a model-provided permission field.
FileTargets = Callable[[dict, object], list[tuple[str, str]]]


def path_read(args, config):
    return [(str(args.get('path') or '.'), 'read')]


def study_read(args, config):
    return [('study', 'read')]


def document_write(args, config):
    return [('deliverables/' + str(args.get('filename') or ''), 'write')]


def study_import(args, config):
    from .file_sandbox import import_paths
    target, files, destination = import_paths(args, config)
    return [(str(target), 'read'), *[(str(p), 'read') for p in files], (str(destination), 'write')]


def file_tool(spec):
    return isinstance(getattr(spec, 'capabilities', None), ToolCapabilities) and spec.capabilities.filesystem != 'none'


def remote_safe(spec):
    """Remote guests may not gain local capabilities through an edited allowlist."""
    caps = spec.capabilities
    return (spec.remote_guest_allowed and caps is not None and not file_tool(spec) and not caps.process and not caps.desktop
            and not (set(caps.data) - {'memory.read', 'qq.read', 'qq.send'})
            and not spec.requires_confirmation and not spec.strong_confirmation)

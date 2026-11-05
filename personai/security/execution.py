"""Shared application execution boundary for paths, outbound tools and processes.

The default backend cannot contain arbitrary subprocesses. It refuses to launch
those in Agent sessions. Admin discovery is an explicit trusted local operation.
A future OS/remote backend must implement the same world for files and processes;
rewriting argv alone is not isolation.
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class ExecutionWorld:
    session_id: str
    root: Path | None
    mode: str
    read_scope: str
    network_tools: bool
    approval_availability: str


@dataclass(frozen=True)
class ProcessLaunch:
    argv: tuple[str, ...]
    cwd: Path


def current_world(config=None) -> ExecutionWorld:
    from personai.agent.tool_context import optional_current, current
    from personai.tools.approval import availability
    if optional_current() is None:
        return ExecutionWorld('', getattr(config, 'workspace_root', None), 'library',
            getattr(config, 'read_scope', 'workspace'), getattr(config, 'read_scope', 'workspace') != 'anywhere', availability())
    from personai.tools.file_sandbox import current_policy
    sid, _ = current()
    policy = current_policy()
    return ExecutionWorld(sid, Path(policy['root']), policy['mode'],
        'anywhere' if policy['mode'] == 'danger-full-access' else 'workspace',
        not policy['network_blocked'] and policy['mode'] != 'danger-full-access', availability())


class ExecutionBackend(Protocol):
    def resolve_path(self, world: ExecutionWorld, path, config, *, must_exist=False): ...
    def check_network(self, world: ExecutionWorld) -> None: ...
    def check_process(self, world: ExecutionWorld) -> None: ...
    def prepare_process(self, world: ExecutionWorld, argv: tuple[str, ...], cwd: Path) -> ProcessLaunch: ...


class ApplicationBackend:
    """Trusted Python handlers only; no OS filesystem/process/network isolation."""
    def resolve_path(self, world, path, config, *, must_exist=False):
        from personai.tools.policy import _locate_workspace_path
        from personai.tools.file_sandbox import apply
        return _locate_workspace_path(path, apply(config), must_exist=must_exist)

    def check_network(self, world):
        if not world.network_tools:
            raise PermissionError('本会话可能包含工作区外的文件内容，联网工具已关闭；切换权限不能恢复，请新建仅使用工作区的会话。')

    def check_process(self, world):
        if world.session_id:
            raise PermissionError('插件进程尚无文件和网络隔离；受管会话不能执行该插件。请使用内置工具。')

    def prepare_process(self, world, argv, cwd):
        self.check_process(world)
        if not argv or any(not isinstance(arg, str) or '\0' in arg for arg in argv):
            raise ValueError('Invalid process arguments')
        return ProcessLaunch(tuple(argv), Path(cwd))


_BACKEND: ExecutionBackend = ApplicationBackend()


def backend() -> ExecutionBackend:
    # Composition point owned by the application, never configurable by a model
    # or by a plugin manifest. No mutable per-session state is stored here.
    return _BACKEND


def resolve_path(path, config, *, must_exist=False):
    return backend().resolve_path(current_world(config), path, config, must_exist=must_exist)


def require_network():
    from personai.tools.policy import load_tools_config
    backend().check_network(current_world(load_tools_config()))


def prepare_process(argv, cwd) -> ProcessLaunch:
    return backend().prepare_process(current_world(), tuple(argv), Path(cwd))

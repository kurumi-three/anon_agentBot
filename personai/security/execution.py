"""Shared application execution boundary for paths, outbound tools and processes.

The default backend cannot contain arbitrary subprocesses. It refuses to launch
those in Agent sessions. Admin discovery is an explicit trusted local operation.
A future OS/remote backend must implement the same world for files and processes;
rewriting argv alone is not isolation.
"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable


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


# --- restricted process sandbox (B4, 0008) ---------------------------------
# A platform-neutral interface for launching a plugin process inside an OS
# sandbox. This is separate from ExecutionBackend above: ExecutionBackend governs
# the in-process tool world (path resolution, network checks, the managed-session
# refusal in check_process), and keeps doing so unchanged. The sandbox below is
# what stdio.py will use to run a restricted plugin once wiring lands; it is not
# referenced yet. Backends report what they actually guarantee, and no backend is
# available off its platform — callers refuse rather than fall back to a bare
# Popen.


@dataclass(frozen=True)
class ProcessSpec:
    """One restricted launch request. The command line is a single string so the
    Windows backend can pass it to CreateProcessW unchanged; ``env`` is the
    explicit minimal environment (None lets the backend build its default)."""
    command_line: str
    cwd: Path
    env: dict[str, str] | None = None


@dataclass(frozen=True)
class SandboxGuarantee:
    """What a sandbox launch actually enforces. Each field is 'full', 'partial'
    or 'none'. A caller must refuse rather than treat a started process as
    isolated when a field it needs is not 'full'."""
    file_read: str
    file_write: str
    network: str
    process_cleanup: str
    resource_limits: str
    notes: tuple[str, ...] = field(default=())


@runtime_checkable
class SandboxedHandle(Protocol):
    """A running restricted process. ``stdin``/``stdout`` are binary streams."""
    stdin: object
    stdout: object

    def stderr_tail(self, limit: int = 800) -> str: ...
    def poll(self) -> int | None: ...
    def wait(self, timeout: float) -> bool: ...
    def terminate(self) -> None: ...


@runtime_checkable
class SandboxSession(Protocol):
    """Owns one isolation scope: an AppContainer profile and its grants. The
    caller grants the read-only runtime and per-call input, and the writable
    output, then launches, then closes to revoke grants and delete the profile.

    ``allow_runtime`` is for a directory every launch shares (the interpreter).
    A backend may grant it once for all launches and processes instead of per
    session, so it is never revoked by close(); per-call paths use allow_read
    and allow_write."""

    def allow_runtime(self, path: Path | str) -> None: ...
    def allow_read(self, path: Path | str) -> None: ...
    def allow_write(self, path: Path | str) -> None: ...
    def launch(self, spec: ProcessSpec) -> SandboxedHandle: ...
    def close(self) -> None: ...


@runtime_checkable
class ProcessSandbox(Protocol):
    def available(self) -> bool: ...
    def guarantee(self) -> SandboxGuarantee: ...
    def open_session(self, name: str) -> SandboxSession: ...


class UnavailableSandbox:
    """The sandbox for a platform with no backend. Every launch path refuses."""

    def __init__(self, reason: str = '当前平台暂不支持受限插件执行。') -> None:
        self._reason = reason

    def available(self) -> bool:
        return False

    def guarantee(self) -> SandboxGuarantee:
        return SandboxGuarantee('none', 'none', 'none', 'none', 'none', (self._reason,))

    def open_session(self, name: str) -> SandboxSession:
        raise PermissionError(self._reason)


class WindowsSandbox:
    """Bridges the ProcessSandbox interface to the AppContainer+Job backend in
    personai.security.sandbox_windows. Imported lazily so this module loads on
    every platform."""

    def available(self) -> bool:
        from personai.security import sandbox_windows
        return sandbox_windows.is_supported()

    def guarantee(self) -> SandboxGuarantee:
        from personai.security import sandbox_windows
        e = sandbox_windows.declared_enforcement()
        return SandboxGuarantee(e.file_read, e.file_write, e.network,
                                e.process_cleanup, e.resource_limits, e.notes)

    def open_session(self, name: str) -> SandboxSession:
        from personai.security import sandbox_windows
        return _WindowsSession(sandbox_windows.SandboxProfile.open(name))


class _WindowsSession:
    """One AppContainer profile and the restricted processes launched under it.
    close() terminates every launched process, revokes grants and deletes the
    profile (and its container directory)."""

    def __init__(self, profile) -> None:
        self._profile = profile
        self._granted: list[Path] = []
        self._procs: list[SandboxedHandle] = []
        self._capabilities: tuple = ()

    def allow_runtime(self, path: Path | str) -> None:
        # Granted once to a fixed capability SID that this session's launches
        # carry; the runtime's ACL is not edited per launch (see
        # sandbox_windows.ensure_runtime_capability).
        from personai.security import sandbox_windows
        capability = sandbox_windows.ensure_runtime_capability(path)
        if capability not in self._capabilities:
            self._capabilities += (capability,)

    def allow_read(self, path: Path | str) -> None:
        self._profile.grant(path, '(OI)(CI)(RX)')
        self._granted.append(Path(path))

    def allow_write(self, path: Path | str) -> None:
        self._profile.grant(path, '(OI)(CI)(M)')
        self._granted.append(Path(path))

    def launch(self, spec: ProcessSpec) -> SandboxedHandle:
        from personai.security import sandbox_windows
        proc = sandbox_windows.SandboxedProcess(
            spec.command_line, self._profile, cwd=spec.cwd, env=spec.env, capabilities=self._capabilities)
        self._procs.append(proc)
        return proc

    def close(self) -> None:
        for proc in self._procs:
            try:
                proc.terminate()
            except OSError:
                pass
        self._procs.clear()
        for path in self._granted:
            if Path(path).exists():
                try:
                    self._profile.revoke(path)
                except Exception:  # noqa: BLE001 — best-effort revoke before delete
                    pass
        self._granted.clear()
        self._profile.delete()

    def __enter__(self) -> '_WindowsSession':
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def process_sandbox() -> ProcessSandbox:
    """The restricted-process backend for this platform. Composed here, never
    chosen by a model or a plugin manifest. Returns an UnavailableSandbox off
    Windows so callers refuse rather than run a plugin unsandboxed."""
    import os
    if os.name == 'nt':
        return WindowsSandbox()
    return UnavailableSandbox()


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
    def check_owner_shell(self, world: ExecutionWorld) -> None: ...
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

    def check_owner_shell(self, world):
        """Decision 0009: the owner shell runs only in the owner's own sessions,
        judged from the host's records. Library calls (no session) are refused
        too: there is nobody to confirm."""
        if not world.session_id:
            raise PermissionError('命令工具只能在本人会话中使用；操作没有执行')
        allowed, label = owner_shell_source(world.session_id)
        if not allowed:
            raise PermissionError(f'{label}；操作没有执行')

    def prepare_process(self, world, argv, cwd):
        self.check_process(world)
        if not argv or any(not isinstance(arg, str) or '\0' in arg for arg in argv):
            raise ValueError('Invalid process arguments')
        return ProcessLaunch(tuple(argv), Path(cwd))


def spec_confirms_owner(session_id: str) -> bool:
    """The saved conversation of a QQ session names the qq channel with no
    sender and no group: the owner's own private chat as stored at creation."""
    from personai.agent import sessions
    spec = sessions.get_harness_spec(session_id)
    conversation = spec.get('conversation') if isinstance(spec, dict) else None
    return (isinstance(conversation, dict) and conversation.get('channel') == 'qq'
            and not conversation.get('senderId') and not conversation.get('groupId'))


def owner_shell_source(session_id: str) -> tuple[bool, str]:
    """Which sessions may run the owner shell (decision 0009, boundary one).

    Answers from the host's own records only: the stored session row and its
    harness spec, never from a model argument, a tool table, or what a channel
    says about itself in a request. Returns (allowed, label): the label is
    "pet", "desktop" or "manual-task" when allowed, otherwise the reason.

    Allowed, and only as a root session (no parent): the pet chat and the
    desktop chat; a task the owner created in the pet space (``taskOrigin`` is
    ``manual``) that can show confirmations; the owner's private QQ chat while
    the owner access tier is ``full`` (decision 0012). Everything else is
    refused: other QQ sessions (friends, groups, the owner in the limited
    tier), scheduled tasks, desk-note tasks, tasks created through the local
    API, child sessions, sessions without a spec, and any other kind or channel.

    Decision 0022: answered by the one rule table in ``capability_rules``.
    """
    from personai.security.capability_rules import allowed
    return allowed('owner_shell', session_id)


def editing_source(session_id: str) -> tuple[bool, str]:
    """Which sessions may change project files with write_file / edit_file
    (decision 0019, ruling 4). Same footing as ``owner_shell_source``: the
    host's records only, root sessions only.

    Allowed: a pet-space conversation (``conversation.channel`` ``desktop``,
    whose workspace the owner chose) and a task the owner created in the pet
    space (``taskOrigin`` ``manual``). Refused: the pet chat (its workspace is
    the app itself), QQ, scheduled and desk-note tasks, tasks from the local
    API, child sessions and anything unknown.

    Decision 0022: answered by the one rule table in ``capability_rules``.
    """
    from personai.security.capability_rules import allowed
    return allowed('edit_project', session_id)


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

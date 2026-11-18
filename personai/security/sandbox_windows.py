r"""Windows AppContainer + Job Object sandbox backend for B4 plugin execution.

This module holds only the Windows-native primitives: an AppContainer profile
(deny-by-default reads, no network capability), a Job Object that owns the
process tree, inheritable stdin/stdout/stderr pipes whose host ends are private,
and an explicit minimal environment block. The logic here was verified by the
0008 probes under D:/b4-probe (two probe suites, each passing four consecutive
runs); this is a straight port, not new behaviour.

Platform边界 (0008): these primitives stay Windows-only and never appear in the
shared process interface. The module imports on any platform so that lint and
import-linter can read it; every operation that needs the OS raises
``SandboxUnavailable`` when ``os.name != 'nt'``. Callers on other platforms must
refuse the operation rather than fall back to an unsandboxed ``Popen``.

``personai.security.execution`` composes these pieces behind the shared
process interface, and ``personai.plugins.stdio`` launches plugins through it.
The shared runtime directory is reached through a fixed capability SID granted
once (``ensure_runtime_capability``); per-call directories are granted to each
launch's own profile and revoked when it ends.
"""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import threading
from contextlib import contextmanager
from ctypes import wintypes as w
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "SandboxError",
    "SandboxUnavailable",
    "Enforcement",
    "declared_enforcement",
    "SandboxProfile",
    "SandboxedProcess",
    "CapabilitySid",
    "ensure_runtime_capability",
    "RUNTIME_CAPABILITY",
    "minimal_environment",
    "is_supported",
]

# Win32 constants (values, not calls — safe on every platform).
_PROC_SECURITY_CAPS = 0x00020009
_PROC_HANDLE_LIST = 0x00020002
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_SUSPENDED = 0x00000004
_CREATE_NO_WINDOW = 0x08000000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_STARTF_USESTDHANDLES = 0x00000100
_JOB_LIMIT_PROC_MEM = 0x00000100
_JOB_LIMIT_ACTIVE = 0x00000008
_JOB_LIMIT_KILL = 0x00002000
_JOBOBJECT_BASIC_PROCESS_ID_LIST = 3
_JOBOBJECT_EXTENDED_LIMIT_INFORMATION = 9
_WAIT_TIMEOUT = 0x102
_WAIT_ABANDONED = 0x80
_SE_GROUP_ENABLED = 0x4
_STILL_ACTIVE = 259
_HANDLE_FLAG_INHERIT = 0x1
_ERROR_ALREADY_EXISTS = 0x800700B7
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_SYNCHRONIZE = 0x00100000

# AppContainer profile names: letters, digits and dots, up to 64 chars.
_PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.]{0,63}")

# icacls rewrites a whole DACL (read, modify, write back). Two concurrent edits of
# the same directory lose each other's ACEs: a grant vanishes, or a revoked ACE
# survives. Concurrent calls of one plugin grant the same package directory, so
# per-launch ACL edits in this process are serialized. Other PersonAI processes
# never edit these directories: each has its own data directory (the instance
# lock keeps two off the same one). The one directory they all share, the
# runtime, is never edited per launch; see ensure_runtime_capability.
_ACL_LOCK = threading.Lock()

# Every PersonAI process derives the same SID from this name. The runtime
# directory is granted to it once; each launch's token carries it.
RUNTIME_CAPABILITY = "PersonAI.PluginRuntime"
_RUNTIME_RIGHTS = "(OI)(CI)(RX)"
# Serializes the runtime's check-then-grant across PersonAI processes in this
# logon session.
_RUNTIME_ACL_MUTEX = "Local\\PersonAI.SandboxRuntimeAcl"

# The five launch stages 0008 requires reported distinctly on failure.
STAGE_PIPE = "pipe"
STAGE_ATTR = "attr"
STAGE_CREATE = "create"
STAGE_JOB = "job"
STAGE_RESUME = "resume"


class SandboxError(RuntimeError):
    """A sandbox launch failed. ``stage`` names which step; ``winerror`` is the
    Win32 error code when one is available."""

    def __init__(self, stage: str, message: str, *, winerror: int | None = None) -> None:
        self.stage = stage
        self.winerror = winerror
        detail = f"{message} (阶段 {stage}" + (f"，错误码 {winerror}" if winerror is not None else "") + ")"
        super().__init__(detail)


class SandboxUnavailable(SandboxError):
    """No sandbox backend is available on this platform or host."""

    def __init__(self, message: str = "当前平台不支持受限进程执行。") -> None:
        super().__init__("unavailable", message)


@dataclass(frozen=True)
class Enforcement:
    """What a backend actually guarantees for one launch. Each field is
    ``'full'``, ``'partial'`` or ``'none'``. A caller must refuse rather than
    treat a started process as isolated when a needed field is not ``'full'``."""

    file_read: str
    file_write: str
    network: str
    process_cleanup: str
    resource_limits: str
    notes: tuple[str, ...] = ()


def declared_enforcement() -> Enforcement:
    """The AppContainer backend's honest current guarantees.

    These reflect what the 0008 probes verified, not an aspiration. The open
    probe (2026-11-10, four runs) showed TCP to loopback/LAN/external, UDP, DNS,
    the probe's named pipes and handles to the host process all denied for the
    plugin and its child, and the process-count and memory limits trigger.
    ``network`` stays ``'partial'`` because that is one machine and a finite
    target list, and IPC was checked only for named pipes and process handles.
    ``resource_limits`` stays ``'partial'`` because CPU time and total Job memory
    are not capped.
    ``file_read`` is ``'partial'`` because system directories (e.g.
    ``C:/Windows``) stay readable even though the host's secrets, config and chat
    databases do not.
    """
    return Enforcement(
        file_read="partial",
        file_write="full",
        network="partial",
        process_cleanup="full",
        resource_limits="partial",
        notes=(
            "系统目录（如 C:/Windows）对受限进程仍可读；宿主密钥、配置与聊天库不授权。",
            "网络与 IPC 只在一台机器上对有限目标实测：TCP、UDP、DNS、命名管道与宿主进程句柄均被拒绝。",
            "进程数上限 8、单进程内存上限 512 MB，已实测触发；CPU 时间与 Job 总内存未设上限。",
        ),
    )


def is_supported() -> bool:
    return os.name == "nt"


# --- lazy Windows bindings -------------------------------------------------
# WinDLL and the function table only exist on Windows, so they are built on
# first use. Structures below use ctypes.wintypes, which imports everywhere.

_bindings = None
_bindings_lock = threading.Lock()


class _SA(ctypes.Structure):
    _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", w.BOOL)]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", w.DWORD)]


class _SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [("AppContainerSid", ctypes.c_void_p), ("Capabilities", ctypes.c_void_p),
                ("CapabilityCount", w.DWORD), ("Reserved", w.DWORD)]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
                ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
                ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
                ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", ctypes.c_void_p), ("hStdOutput", ctypes.c_void_p),
                ("hStdError", ctypes.c_void_p), ("lpAttributeList", ctypes.c_void_p)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", ctypes.c_void_p), ("hThread", ctypes.c_void_p),
                ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("ro", "wo", "oo", "rb", "wb", "ob")]


class _EXT_LIMIT(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BASIC_LIMIT), ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _Win:
    """Resolved Win32 entry points. Built once, on Windows only."""

    def __init__(self) -> None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        ue = ctypes.WinDLL("userenv", use_last_error=True)
        kb = ctypes.WinDLL("kernelbase", use_last_error=True)
        p = ctypes.POINTER
        v = ctypes.c_void_p

        def sig(lib, name, restype, *argtypes):
            fn = getattr(lib, name)
            fn.restype = restype
            fn.argtypes = list(argtypes)
            return fn

        self.CreatePipe = sig(k32, "CreatePipe", w.BOOL, p(v), p(v), v, w.DWORD)
        self.SetHandleInformation = sig(k32, "SetHandleInformation", w.BOOL, v, w.DWORD, w.DWORD)
        self.CreateFileW = sig(k32, "CreateFileW", v, w.LPCWSTR, w.DWORD, w.DWORD, v, w.DWORD, w.DWORD, v)
        self.InitAttrList = sig(k32, "InitializeProcThreadAttributeList", w.BOOL, v, w.DWORD, w.DWORD, p(ctypes.c_size_t))
        self.UpdateAttr = sig(k32, "UpdateProcThreadAttribute", w.BOOL, v, w.DWORD, ctypes.c_size_t, v,
                              ctypes.c_size_t, v, v)
        self.DeleteAttrList = sig(k32, "DeleteProcThreadAttributeList", None, v)
        self.CreateProcessW = sig(k32, "CreateProcessW", w.BOOL, w.LPCWSTR, v, v, v, w.BOOL, w.DWORD, v, w.LPCWSTR, v, v)
        self.CreateJobObjectW = sig(k32, "CreateJobObjectW", v, v, w.LPCWSTR)
        self.SetInfoJob = sig(k32, "SetInformationJobObject", w.BOOL, v, ctypes.c_int, v, w.DWORD)
        self.QueryInfoJob = sig(k32, "QueryInformationJobObject", w.BOOL, v, ctypes.c_int, v, w.DWORD, p(w.DWORD))
        self.AssignJob = sig(k32, "AssignProcessToJobObject", w.BOOL, v, v)
        self.TerminateJob = sig(k32, "TerminateJobObject", w.BOOL, v, w.UINT)
        self.ResumeThread = sig(k32, "ResumeThread", w.DWORD, v)
        self.TerminateProcess = sig(k32, "TerminateProcess", w.BOOL, v, w.UINT)
        self.WaitForSingle = sig(k32, "WaitForSingleObject", w.DWORD, v, w.DWORD)
        self.GetExitCode = sig(k32, "GetExitCodeProcess", w.BOOL, v, p(w.DWORD))
        self.OpenProcess = sig(k32, "OpenProcess", v, w.DWORD, w.BOOL, w.DWORD)
        self.CloseHandle = sig(k32, "CloseHandle", w.BOOL, v)
        self.CreateMutexW = sig(k32, "CreateMutexW", v, v, w.BOOL, w.LPCWSTR)
        self.ReleaseMutex = sig(k32, "ReleaseMutex", w.BOOL, v)
        self.LocalFree = sig(k32, "LocalFree", v, v)
        self.ConvertSidToStr = sig(adv, "ConvertSidToStringSidW", w.BOOL, v, p(w.LPWSTR))
        self.FreeSid = sig(adv, "FreeSid", v, v)
        self.GetLengthSid = sig(adv, "GetLengthSid", w.DWORD, v)
        self.DeriveCapSids = sig(kb, "DeriveCapabilitySidsFromName", w.BOOL, w.LPCWSTR, p(v), p(w.DWORD),
                                 p(v), p(w.DWORD))
        self.CreateProfile = sig(ue, "CreateAppContainerProfile", ctypes.c_long,
                                 w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, v, w.DWORD, p(v))
        self.DeriveSid = sig(ue, "DeriveAppContainerSidFromAppContainerName", ctypes.c_long, w.LPCWSTR, p(v))
        self.DeleteProfile = sig(ue, "DeleteAppContainerProfile", ctypes.c_long, w.LPCWSTR)
        self.ConvertStrToSid = sig(adv, "ConvertStringSidToSidW", w.BOOL, w.LPCWSTR, p(v))


def _win() -> _Win:
    global _bindings
    if not is_supported():
        raise SandboxUnavailable()
    if _bindings is None:
        with _bindings_lock:
            if _bindings is None:
                _bindings = _Win()
    return _bindings


def _last_error() -> int:
    return ctypes.get_last_error()


# --- environment ------------------------------------------------------------

def minimal_environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    """A minimal environment for a restricted child. Never inherits the host
    environment wholesale.

    ``LOCALAPPDATA`` must be present or ``CreateProcessW`` fails with 203
    (``ERROR_ENVVAR_NOT_FOUND``); Windows then rewrites ``LOCALAPPDATA``,
    ``TEMP`` and ``TMP`` to the container's own directory. ``PATH`` is pinned to
    System32 so the child cannot pick up tools from the host's ``PATH``.
    """
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    keep = {
        "SystemRoot": system_root,
        "WINDIR": os.environ.get("WINDIR", system_root),
        "PATH": str(Path(system_root) / "System32"),
        "PYTHONIOENCODING": "utf-8",
    }
    for name in ("COMSPEC", "LOCALAPPDATA"):
        value = os.environ.get(name)
        if value:
            keep[name] = value
    if extra:
        keep.update(extra)
    return keep


def _env_buffer(env: dict[str, str]) -> ctypes.Array:
    text = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
    return ctypes.create_unicode_buffer(text, len(text))


# --- AppContainer profile ---------------------------------------------------

@dataclass
class SandboxProfile:
    """An AppContainer profile and its SID. The caller owns the lifecycle:
    ``close()`` frees the SID; ``delete()`` also removes the profile and its
    container directory. Grants and revokes target the container SID."""

    name: str
    _sid: int | None = field(default=None, repr=False)
    _sid_string: str | None = field(default=None, repr=False)
    _created: bool = field(default=False, repr=False)

    @classmethod
    def open(cls, name: str, *, display: str = "PersonAI sandbox",
             description: str = "PersonAI restricted plugin") -> "SandboxProfile":
        if not _PROFILE_NAME.fullmatch(name):
            raise SandboxError("profile", f"无效的 AppContainer 档名：{name!r}")
        b = _win()
        sid = ctypes.c_void_p()
        hr = b.CreateProfile(name, display, description, None, 0, ctypes.byref(sid))
        created = False
        if (hr & 0xFFFFFFFF) == _ERROR_ALREADY_EXISTS:
            hr = b.DeriveSid(name, ctypes.byref(sid))
        elif hr == 0:
            created = True
        if hr != 0:
            raise SandboxError("profile", "无法建立 AppContainer 档。", winerror=hr & 0xFFFFFFFF)
        out = ctypes.c_wchar_p()
        sid_string = None
        if b.ConvertSidToStr(sid.value, ctypes.byref(out)):
            sid_string = out.value
            b.LocalFree(out)
        return cls(name=name, _sid=sid.value, _sid_string=sid_string, _created=created)

    @property
    def sid(self) -> int:
        if self._sid is None:
            raise SandboxError("profile", "AppContainer 档已关闭。")
        return self._sid

    @property
    def sid_string(self) -> str:
        if not self._sid_string:
            raise SandboxError("profile", "AppContainer SID 不可用。")
        return self._sid_string

    def grant(self, path: Path | str, permissions: str) -> None:
        """Add an inheritable ACE for the container SID on ``path`` and its tree.

        Only grant leaf directories (the runtime, a per-call input, a per-call
        output); never grant a parent, because a child directory inherits a
        parent grant and that is exactly how an unrelated path can leak.
        """
        with _ACL_LOCK:
            _icacls(str(path), "/grant", f"*{self.sid_string}:{permissions}", "/T", "/C", what="grant")

    def revoke(self, path: Path | str) -> None:
        with _ACL_LOCK:
            _icacls(str(path), "/remove", f"*{self.sid_string}", "/T", "/C", what="revoke")

    def granted(self, path: Path | str) -> bool:
        """True if the container SID still appears in ``path``'s ACL. Use it to
        confirm a revoke, mindful that inherited ``(I)`` ACEs survive /remove."""
        return bool(self._sid_string) and self._sid_string in _acl_text(path)

    def close(self) -> None:
        if self._sid is not None:
            _win().FreeSid(self._sid)
            self._sid = None

    def delete(self) -> None:
        """Free the SID and remove the profile (and its container directory)."""
        self.close()
        hr = _win().DeleteProfile(self.name)
        if hr != 0 and (hr & 0xFFFFFFFF) != _ERROR_ALREADY_EXISTS:
            raise SandboxError("profile", "无法删除 AppContainer 档。", winerror=hr & 0xFFFFFFFF)


# icacls is a console program; in the windowed app every call would flash a console.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _icacls(*args: str, what: str) -> None:
    result = subprocess.run(["icacls", *args], capture_output=True, encoding="utf-8",
                            errors="replace", check=False, creationflags=_NO_WINDOW)
    if result.returncode != 0:
        raise SandboxError(what, f"icacls {what} 失败。", winerror=result.returncode)


def _acl_text(path: Path | str) -> str:
    result = subprocess.run(["icacls", str(path)], capture_output=True, encoding="utf-8",
                            errors="replace", check=False, creationflags=_NO_WINDOW)
    return result.stdout or ""


# --- runtime capability -----------------------------------------------------

@dataclass(frozen=True)
class CapabilitySid:
    """A capability SID derived from a name. The same name derives the same SID
    in every process, so a directory granted to it once is reachable by every
    AppContainer launched with it, and by nothing launched without it."""

    name: str
    sid_string: str
    raw: bytes = field(repr=False)

    @classmethod
    def derive(cls, name: str) -> "CapabilitySid":
        b = _win()
        groups, group_count = ctypes.c_void_p(), w.DWORD()
        caps, cap_count = ctypes.c_void_p(), w.DWORD()
        if not b.DeriveCapSids(name, ctypes.byref(groups), ctypes.byref(group_count),
                               ctypes.byref(caps), ctypes.byref(cap_count)):
            raise SandboxError("capability", "无法派生能力 SID。", winerror=_last_error())
        try:
            if cap_count.value < 1:
                raise SandboxError("capability", "没有派生出能力 SID。")
            sid = ctypes.c_void_p.from_address(caps.value).value
            raw = ctypes.string_at(sid, b.GetLengthSid(sid))
            out = ctypes.c_wchar_p()
            if not b.ConvertSidToStr(sid, ctypes.byref(out)):
                raise SandboxError("capability", "无法读取能力 SID。", winerror=_last_error())
            sid_string = out.value
            b.LocalFree(out)
        finally:
            # Each SID and both arrays were allocated for the caller.
            size = ctypes.sizeof(ctypes.c_void_p)
            for array, count in ((groups, group_count.value), (caps, cap_count.value)):
                if array.value:
                    for i in range(count):
                        b.LocalFree(ctypes.c_void_p.from_address(array.value + size * i).value)
                    b.LocalFree(array.value)
        return cls(name=name, sid_string=sid_string, raw=raw)

    @classmethod
    def well_known(cls, name: str, sid_string: str) -> "CapabilitySid":
        """A system capability by its SID string, such as internetClient."""
        b = _win()
        sid = ctypes.c_void_p()
        if not b.ConvertStrToSid(sid_string, ctypes.byref(sid)):
            raise SandboxError("capability", f"无效的能力 SID：{sid_string}", winerror=_last_error())
        try:
            raw = ctypes.string_at(sid, b.GetLengthSid(sid))
        finally:
            b.LocalFree(sid)
        return cls(name=name, sid_string=sid_string, raw=raw)


@contextmanager
def _named_mutex(name: str, timeout_ms: int = 30_000):
    """Hold a named mutex. A mutex abandoned by a dead owner counts as acquired;
    whatever that owner left half-done must be checked by the caller."""
    b = _win()
    handle = b.CreateMutexW(None, False, name)
    if not handle:
        raise SandboxError("runtime", "无法创建运行时授权互斥量。", winerror=_last_error())
    try:
        state = b.WaitForSingle(handle, timeout_ms)
        if state == _WAIT_TIMEOUT:
            raise SandboxError("runtime", "等待运行时授权超时。")
        if state not in (0, _WAIT_ABANDONED):
            raise SandboxError("runtime", "等待运行时授权失败。", winerror=_last_error())
        try:
            yield
        finally:
            b.ReleaseMutex(handle)
    finally:
        b.CloseHandle(handle)


def ensure_runtime_capability(path: Path | str) -> CapabilitySid:
    """Make the runtime directory readable through PersonAI's runtime capability.

    Every launch, in every PersonAI process, shares the runtime. Granting it to
    each launch's own SID and revoking afterwards meant processes rewriting the
    same DACL at once, which loses ACEs. Instead the runtime is granted
    read+execute to one fixed capability SID, once, and never revoked; launches
    carry the capability and leave the runtime's ACL alone. The grant stays after
    PersonAI exits. It adds nothing for ordinary processes, which can already
    read the runtime; it lets AppContainer processes that carry the capability
    read it too.

    Check-then-grant runs under a named mutex, so another PersonAI process never
    acts on a grant that has reached the directory but not yet the files below.
    The check covers every entry in the tree, not only the root, so a grant cut
    short (a crash, a power loss) or a file added without the inherited entry is
    granted again rather than trusted.
    """
    capability = CapabilitySid.derive(RUNTIME_CAPABILITY)
    with _named_mutex(_RUNTIME_ACL_MUTEX):
        if not _runtime_granted(path, capability):
            _icacls(str(path), "/grant", f"*{capability.sid_string}:{_RUNTIME_RIGHTS}", "/T", "/C", what="runtime")
            if not _runtime_granted(path, capability):
                _grant_stragglers(Path(path), capability)
            if not _runtime_granted(path, capability):
                raise SandboxError("runtime", "运行时目录授权后仍未生效。")
    return capability


def _grant_stragglers(root: Path, capability: CapabilitySid) -> None:
    """Grant entries the directory grant did not reach: a file that does not
    inherit from its folder keeps its own DACL, and ``/T`` leaves it alone. A
    link is refused, never granted, because icacls would grant its target."""
    for entry in sorted(root.rglob("*")):
        if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
            raise SandboxError("runtime", f"运行时目录中有链接，无法授权：{entry.relative_to(root)}")
        if capability.sid_string in _acl_text(entry):
            continue
        rights = _RUNTIME_RIGHTS if entry.is_dir() else "(RX)"
        _icacls(str(entry), "/grant", f"*{capability.sid_string}:{rights}", what="runtime")


def _runtime_granted(path: Path | str, capability: CapabilitySid) -> bool:
    """True if the directory holds the capability's grant and every entry below
    it carries the capability. icacls /T prints one blank-line-separated block
    per entry; the trailing summary line has no ACE and is skipped."""
    result = subprocess.run(["icacls", str(path), "/T", "/C"], capture_output=True, encoding="utf-8",
                            errors="replace", check=False, creationflags=_NO_WINDOW)
    if result.returncode != 0:
        return False
    blocks = [b for b in (result.stdout or "").replace("\r\n", "\n").split("\n\n") if ":(" in b]
    if not blocks or f"{capability.sid_string}:{_RUNTIME_RIGHTS}" not in blocks[0]:
        return False
    return all(f"{capability.sid_string}:" in block for block in blocks)


# --- restricted process -----------------------------------------------------

class SandboxedProcess:
    """A process launched inside an AppContainer and owned by a Job Object.

    stdin/stdout/stderr are pipes whose host ends are private (not inheritable).
    The process is created suspended, assigned to the Job, then resumed, so there
    is no window between running and being owned. ``stdin``/``stdout`` are binary
    streams; ``stderr`` is drained to a bounded tail. ``terminate()`` kills the
    whole Job tree and releases every handle, and is safe to call more than once.
    ``capabilities`` are extra capability SIDs the token carries, such as the
    runtime capability.
    """

    def __init__(self, command_line: str, profile: SandboxProfile, *, cwd: Path | str,
                 env: dict[str, str] | None = None, capabilities: tuple[CapabilitySid, ...] = (),
                 exact_env: bool = False, merge_stderr: bool = False,
                 active_processes: int = 8, process_memory: int = 512 * 1024 * 1024) -> None:
        """``exact_env`` passes ``env`` as the whole environment block (it must
        hold ``LOCALAPPDATA``) instead of adding it to the minimal one.
        ``merge_stderr`` sends stderr into the stdout pipe. The Job limits
        default to the 0008 plugin values."""
        b = _win()
        self._win = b
        self._profile = profile
        self.command_line = command_line
        self._proc: int | None = None
        self._job: int | None = None
        self.pid: int | None = None
        self._closed = False
        self._lock = threading.RLock()
        self._stderr: list[bytes] = []
        self.stdin = None
        self.stdout = None

        sa = _SA(ctypes.sizeof(_SA), None, True)
        in_rd, in_wr = ctypes.c_void_p(), ctypes.c_void_p()
        out_rd, out_wr = ctypes.c_void_p(), ctypes.c_void_p()
        err_rd, err_wr = ctypes.c_void_p(), ctypes.c_void_p()
        pairs = ((in_rd, in_wr), (out_rd, out_wr)) + (() if merge_stderr else ((err_rd, err_wr),))
        for rd, wr in pairs:
            if not b.CreatePipe(ctypes.byref(rd), ctypes.byref(wr), ctypes.addressof(sa), 0):
                err = _last_error()
                self._close_raw(in_rd, in_wr, out_rd, out_wr, err_rd, err_wr)
                raise SandboxError(STAGE_PIPE, "无法创建管道。", winerror=err)
        # The host keeps the stdin write end and the stdout/stderr read ends; the
        # child must not inherit them.
        for handle in (in_wr, out_rd) + (() if merge_stderr else (err_rd,)):
            b.SetHandleInformation(handle.value, _HANDLE_FLAG_INHERIT, 0)

        # The SID buffers must outlive CreateProcessW, which reads them.
        cap_buffers = [ctypes.create_string_buffer(c.raw, len(c.raw)) for c in capabilities]
        cap_array = (_SID_AND_ATTRIBUTES * len(cap_buffers))(
            *[_SID_AND_ATTRIBUTES(ctypes.addressof(buf), _SE_GROUP_ENABLED) for buf in cap_buffers])
        caps = _SECURITY_CAPABILITIES(profile.sid, ctypes.addressof(cap_array) if cap_buffers else None,
                                      len(cap_buffers), 0)
        size = ctypes.c_size_t(0)
        b.InitAttrList(None, 2, 0, ctypes.byref(size))
        attrs = ctypes.create_string_buffer(size.value)
        child_ends = (in_rd.value, out_wr.value) + (() if merge_stderr else (err_wr.value,))
        handles = (ctypes.c_void_p * len(child_ends))(*child_ends)
        ok = (b.InitAttrList(ctypes.addressof(attrs), 2, 0, ctypes.byref(size))
              and b.UpdateAttr(ctypes.addressof(attrs), 0, _PROC_SECURITY_CAPS,
                               ctypes.addressof(caps), ctypes.sizeof(caps), None, None)
              and b.UpdateAttr(ctypes.addressof(attrs), 0, _PROC_HANDLE_LIST,
                               ctypes.addressof(handles), ctypes.sizeof(handles), None, None))
        if not ok:
            err = _last_error()
            self._close_raw(in_rd, in_wr, out_rd, out_wr, err_rd, err_wr)
            raise SandboxError(STAGE_ATTR, "无法配置进程属性列表。", winerror=err)

        si = _STARTUPINFOEXW()
        si.cb = ctypes.sizeof(si)
        si.dwFlags = _STARTF_USESTDHANDLES
        si.hStdInput, si.hStdOutput = in_rd.value, out_wr.value
        si.hStdError = out_wr.value if merge_stderr else err_wr.value
        si.lpAttributeList = ctypes.addressof(attrs)
        pi = _PROCESS_INFORMATION()
        cmd_buf = ctypes.create_unicode_buffer(command_line)
        if exact_env:
            block = dict(env or {})
        else:
            block = minimal_environment(env) if env is not None else minimal_environment()
        env_buf = _env_buffer(block)
        flags = (_EXTENDED_STARTUPINFO_PRESENT | _CREATE_SUSPENDED | _CREATE_NO_WINDOW
                 | _CREATE_UNICODE_ENVIRONMENT)
        created = b.CreateProcessW(None, cmd_buf, None, None, True, flags,
                                   ctypes.addressof(env_buf), str(cwd), ctypes.addressof(si), ctypes.byref(pi))
        err = _last_error()
        b.DeleteAttrList(ctypes.addressof(attrs))
        # The child's ends belong to it now; the host drops them either way.
        for handle in (in_rd, out_wr) + (() if merge_stderr else (err_wr,)):
            b.CloseHandle(handle.value)
        if not created:
            self._close_raw(in_wr, out_rd, err_rd)
            raise SandboxError(STAGE_CREATE, "无法创建受限进程。", winerror=err)

        job = b.CreateJobObjectW(None, None)
        info = _EXT_LIMIT()
        info.BasicLimitInformation.LimitFlags = _JOB_LIMIT_KILL | _JOB_LIMIT_ACTIVE | _JOB_LIMIT_PROC_MEM
        info.BasicLimitInformation.ActiveProcessLimit = active_processes
        info.ProcessMemoryLimit = process_memory
        assigned = (job and b.SetInfoJob(job, _JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
                                         ctypes.addressof(info), ctypes.sizeof(info))
                    and b.AssignJob(job, pi.hProcess))
        if not assigned:
            err = _last_error()
            b.TerminateProcess(pi.hProcess, 1)
            b.CloseHandle(pi.hThread)
            b.CloseHandle(pi.hProcess)
            if job:
                b.CloseHandle(job)
            self._close_raw(in_wr, out_rd, err_rd)
            raise SandboxError(STAGE_JOB, "无法将进程纳入 Job。", winerror=err)

        resumed = b.ResumeThread(pi.hThread)
        b.CloseHandle(pi.hThread)
        if resumed == 0xFFFFFFFF:
            err = _last_error()
            b.TerminateJob(job, 1)
            b.CloseHandle(pi.hProcess)
            b.CloseHandle(job)
            self._close_raw(in_wr, out_rd, err_rd)
            raise SandboxError(STAGE_RESUME, "无法恢复受限进程主线程。", winerror=err)

        self._proc = pi.hProcess
        self._job = job
        self.pid = pi.dwProcessId
        import msvcrt  # local: Windows-only, keeps the module importable elsewhere
        self.stdin = os.fdopen(msvcrt.open_osfhandle(in_wr.value, 0), "wb", buffering=0)
        self.stdout = os.fdopen(msvcrt.open_osfhandle(out_rd.value, os.O_RDONLY), "rb")
        if not merge_stderr:
            self._stderr_fd = msvcrt.open_osfhandle(err_rd.value, os.O_RDONLY)
            threading.Thread(target=self._drain_stderr, daemon=True).start()

    @staticmethod
    def _close_raw(*handles: ctypes.c_void_p) -> None:
        closer = ctypes.WinDLL("kernel32").CloseHandle if is_supported() else None
        if closer is None:
            return
        for handle in handles:
            if handle and handle.value:
                closer(handle.value)

    def _drain_stderr(self) -> None:
        try:
            while True:
                chunk = os.read(self._stderr_fd, 4096)
                if not chunk:
                    break
                self._stderr.append(chunk)
                if len(self._stderr) > 64:
                    del self._stderr[0]
        except OSError:
            pass
        finally:
            try:
                os.close(self._stderr_fd)
            except OSError:
                pass

    def stderr_tail(self, limit: int = 800) -> str:
        return b"".join(self._stderr).decode("utf-8", "replace")[-limit:]

    def poll(self) -> int | None:
        if self._proc is None:
            return None
        code = w.DWORD()
        self._win.GetExitCode(self._proc, ctypes.byref(code))
        return None if code.value == _STILL_ACTIVE else code.value

    def wait(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds; return True if the process exited."""
        if self._proc is None:
            return True
        return self._win.WaitForSingle(self._proc, int(timeout * 1000)) != _WAIT_TIMEOUT

    def job_members(self) -> list[int]:
        if self._job is None:
            return []
        cap = 128
        buf = ctypes.create_string_buffer(8 + 8 * cap)
        returned = w.DWORD()
        if not self._win.QueryInfoJob(self._job, _JOBOBJECT_BASIC_PROCESS_ID_LIST,
                                      ctypes.addressof(buf), len(buf), ctypes.byref(returned)):
            return []
        import struct
        _, count = struct.unpack_from("<II", buf.raw, 0)
        return list(struct.unpack_from("<%dQ" % min(count, cap), buf.raw, 8))

    def kill(self) -> None:
        """End every process in the Job and wait for them, keeping the handles
        and streams open so the caller can finish reading output first."""
        with self._lock:
            if self._closed or self._job is None:
                return
            self._win.TerminateJob(self._job, 1)
            if self._proc is not None:
                self._win.WaitForSingle(self._proc, 5000)

    def terminate(self) -> None:
        """Kill the whole Job tree and release every handle. Idempotent."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            b = self._win
            if self._job is not None:
                b.TerminateJob(self._job, 1)
            if self._proc is not None:
                b.WaitForSingle(self._proc, 5000)
            for stream in (self.stdin, self.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            if self._proc is not None:
                b.CloseHandle(self._proc)
                self._proc = None
            if self._job is not None:
                b.CloseHandle(self._job)
                self._job = None

    def __enter__(self) -> "SandboxedProcess":
        return self

    def __exit__(self, *exc: object) -> None:
        self.terminate()

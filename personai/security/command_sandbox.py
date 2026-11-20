"""Run one PowerShell command inside an AppContainer (decision 0021).

The pet space's own command tool. Unlike the owner shell (0009), the command
cannot reach the user's other files: the AppContainer reads and writes only
what is granted, and grants are made here, by the host.

What a command gets:

- The session's project: read and write, through a capability SID derived from
  the project's real path. Granted once per project and kept (DSH keeps its
  workspace ACE too), so concurrent commands never revoke each other. The
  project's ``.git`` stays readable but not writable: hooks and config would
  otherwise run code outside the sandbox on the user's next ``git commit``.
- Toolchain directories the user approved: read and execute, through one fixed
  capability SID, granted once and kept. A directory the current user cannot
  change the permissions of is never granted by raising privileges.
- The internet (``internetClient``). Loopback stays closed unless the user, as
  an administrator, exempts the fixed container name once.
- Its own temporary directory (the container's, set by Windows).

One fixed AppContainer name, so a loopback exemption made once keeps working.
Every launch has its own Job: the whole process tree ends with the call.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

CONTAINER_NAME = "PersonAI.Command"
TOOLCHAIN_CAPABILITY = "PersonAI.CommandToolchain"
INTERNET_CLIENT_SID = "S-1-15-3-1"
LOOPBACK_EXEMPT_COMMAND = f"CheckNetIsolation LoopbackExempt -a -n={CONTAINER_NAME}"
MAX_PROCESSES = 64
MAX_PROCESS_MEMORY = 4 * 1024 * 1024 * 1024

_PROJECT_RIGHTS = "(OI)(CI)(M)"
_READ_RIGHTS = "(OI)(CI)(RX)"
# Grants are check-then-change on shared directories; one PersonAI process at
# a time, as for the 0008 runtime grant.
_GRANT_MUTEX = "Local\\PersonAI.CommandGrants"
_lock = threading.Lock()

# Programs a command may name without asking: they live in System32 or in the
# PowerShell directory, which the container can already read.
_SYSTEM_DIRS = ("System32", r"System32\WindowsPowerShell\v1.0")


class CommandSandboxError(RuntimeError):
    """The command was not run. ``stage`` names the step that failed."""

    def __init__(self, stage: str, message: str) -> None:
        self.stage = stage
        super().__init__(message)


@dataclass(frozen=True)
class CommandOutcome:
    reason: str          # "exit", "timeout" or "cancelled"
    exit_code: Optional[int]
    output: str
    seconds: float


def system_root() -> Path:
    return Path(os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows")


def powershell_path() -> Path:
    return system_root() / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def system_directories() -> tuple[Path, ...]:
    root = system_root()
    return tuple(root / part for part in _SYSTEM_DIRS)


# --- grant records ----------------------------------------------------------
# A small JSON file in the data directory: which toolchain directories the user
# approved, and which projects carry a standing grant (so they can be removed).

def _state_path() -> Path:
    from personai.config import get_personai_dir
    return get_personai_dir() / "command-sandbox.json"


def _load_state() -> dict:
    try:
        data = json.loads(_state_path().read_text("utf-8"))
    except (OSError, ValueError):
        return {"toolchain": [], "projects": []}
    if not isinstance(data, dict):
        return {"toolchain": [], "projects": []}
    return {"toolchain": [str(x) for x in data.get("toolchain") or [] if isinstance(x, str)],
            "projects": [str(x) for x in data.get("projects") or [] if isinstance(x, str)]}


def _save_state(state: dict) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=1), "utf-8")
    os.replace(temporary, path)


def _key(path: Path | str) -> str:
    return os.path.normcase(str(Path(path)))


def approved_toolchain() -> list[Path]:
    """Toolchain directories the user approved, in the order approved."""
    return [Path(item) for item in _load_state()["toolchain"]]


# --- which directories a command needs -------------------------------------

def _host_path_entries() -> list[Path]:
    seen, out = set(), []
    for raw in (os.environ.get("PATH") or "").split(os.pathsep):
        raw = raw.strip().strip('"')
        if not raw:
            continue
        path = Path(raw)
        if not path.is_absolute():
            continue
        key = _key(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def _executable_names(name: str) -> list[str]:
    exts = [e.lower() for e in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if e]
    if Path(name).suffix.lower() in exts:
        return [name]
    return [name + ext for ext in exts]


def locate_program(name: str) -> Optional[Path]:
    """The directory holding ``name`` on the user's PATH, or None."""
    if not name or any(sep in name for sep in ("\\", "/", ":")):
        return None
    for directory in _host_path_entries():
        for candidate in _executable_names(name):
            if (directory / candidate).is_file():
                return directory
    return None


def _inside(path: Path, roots) -> bool:
    key = _key(path)
    return any(key == _key(root) or key.startswith(_key(root).rstrip("\\/") + os.sep) for root in roots)


def needed_directories(programs: list[str], project: Path) -> list[Path]:
    """Toolchain directories the named programs live in that the sandbox
    cannot read yet: not System32, not the project, not already approved, and
    not readable by every app package already (as ``C:\\Program Files\\Git``
    usually is)."""
    known = [*system_directories(), project, *approved_toolchain()]
    out: list[Path] = []
    for name in programs:
        directory = locate_program(name)
        if directory is None or _inside(directory, known) or any(_key(directory) == _key(d) for d in out):
            continue
        if open_to_app_packages(directory):
            continue
        if _toolchain_granted(directory):
            # Granted outside PersonAI (an administrator ran icacls): remember it.
            _remember_toolchain(directory)
            continue
        out.append(directory)
    return out


def _toolchain_granted(directory: Path) -> bool:
    from personai.security.sandbox_windows import CapabilitySid
    try:
        sid = CapabilitySid.derive(TOOLCHAIN_CAPABILITY).sid_string
    except Exception:  # noqa: BLE001 - unknown means not granted
        return False
    return _has_grant(directory, sid, _READ_RIGHTS)


def _remember_toolchain(directory: Path) -> None:
    with _lock:
        state = _load_state()
        if _key(directory) not in {_key(p) for p in state["toolchain"]}:
            state["toolchain"].append(str(directory))
            _save_state(state)


def admin_grant_command(directory: Path) -> str:
    """What the user can run once as an administrator to let the sandbox read
    ``directory``; PersonAI never runs it itself."""
    from personai.security.sandbox_windows import CapabilitySid
    sid = CapabilitySid.derive(TOOLCHAIN_CAPABILITY).sid_string
    return f'icacls "{directory}" /grant "*{sid}:{_READ_RIGHTS}" /T'


# "ALL APPLICATION PACKAGES": a directory granted to it is readable from any
# AppContainer without a grant of ours.
_ALL_APP_PACKAGES = "S-1-15-2-1"
_readable_cache: dict[str, bool] = {}


def open_to_app_packages(directory: Path) -> bool:
    """True when ``directory`` already allows read+execute to all app packages."""
    key = _key(directory)
    if key in _readable_cache:
        return _readable_cache[key]
    quoted = str(directory).replace("'", "''")
    script = (f"$a = Get-Acl -LiteralPath '{quoted}'; "
              "$sid = New-Object Security.Principal.SecurityIdentifier 'S-1-15-2-1'; "
              "$ok = $a.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) | Where-Object { "
              "$_.IdentityReference -eq $sid -and $_.AccessControlType -eq 'Allow' -and "
              "($_.FileSystemRights -band [Security.AccessControl.FileSystemRights]::ReadAndExecute) -eq "
              "[Security.AccessControl.FileSystemRights]::ReadAndExecute }; "
              "if ($ok) { 'yes' } else { 'no' }")
    try:
        result = subprocess.run([str(powershell_path()), "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, encoding="utf-8", errors="replace",
                                timeout=15, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        open_ = (result.stdout or "").strip() == "yes"
    except (OSError, subprocess.SubprocessError):
        open_ = False
    _readable_cache[key] = open_
    return open_


def _cache_readable(directories: list[Path]) -> None:
    """Answer ``open_to_app_packages`` for many directories in one PowerShell.

    One process per directory made the first sandboxed command of a session
    take tens of seconds on a long PATH (measured on this machine: 47 PATH
    entries x ~0.6s = 28s). The script prints one ``yes``/``no`` per directory
    in the order given, so paths are never parsed back. A short answer leaves
    the cache untouched and the per-directory path above still decides.
    """
    todo = [d for d in directories if _key(d) not in _readable_cache]
    if not todo:
        return
    listed = ",\n".join("'" + str(d).replace("'", "''") + "'" for d in todo)
    script = (
        "$sid = New-Object Security.Principal.SecurityIdentifier 'S-1-15-2-1'; "
        "$want = [Security.AccessControl.FileSystemRights]::ReadAndExecute; "
        "foreach ($d in @(" + listed + ")) { "
        "try { $a = Get-Acl -LiteralPath $d -ErrorAction Stop } catch { Write-Output 'no'; continue }; "
        "$ok = $a.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) | Where-Object { "
        "$_.IdentityReference -eq $sid -and $_.AccessControlType -eq 'Allow' -and "
        "($_.FileSystemRights -band $want) -eq $want }; "
        "if ($ok) { Write-Output 'yes' } else { Write-Output 'no' } }"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(
            [str(powershell_path()), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True, encoding="utf-8", errors="replace", timeout=60, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        answers = (result.stdout or "").split()
    except (OSError, subprocess.SubprocessError):
        return
    if len(answers) != len(todo):
        return
    for directory, answer in zip(todo, answers):
        _readable_cache[_key(directory)] = answer.strip().lower() == "yes"


# --- granting -----------------------------------------------------------------

def _icacls(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["icacls", *args], capture_output=True, encoding="utf-8", errors="replace",
                          check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def can_change_permissions(path: Path) -> bool:
    """True when this (non-elevated) process may edit ``path``'s ACL. Opens a
    handle for WRITE_DAC and closes it; nothing is changed."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes as w
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = w.HANDLE
    k32.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    k32.CloseHandle.argtypes = [w.HANDLE]
    handle = k32.CreateFileW(str(path), 0x00040000, 7, None, 3, 0x02000000, None)
    if handle in (None, w.HANDLE(-1).value):
        return False
    k32.CloseHandle(handle)
    return True


def _has_grant(path: Path, sid: str, rights: str) -> bool:
    result = _icacls(str(path))
    return result.returncode == 0 and f"{sid}:{rights}" in (result.stdout or "")


def _refuse_links(root: Path) -> None:
    from personai.security.sandbox_windows import SandboxError
    for item in [root, *root.parents]:
        try:
            if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
                raise SandboxError("grant", f"路径中有符号链接或目录联接，不能授权：{item}")
        except OSError:
            continue


def project_capability(project: Path):
    """The capability SID for one project, derived from its real path."""
    from personai.security.sandbox_windows import CapabilitySid
    digest = hashlib.sha256(_key(project.resolve()).encode("utf-8")).hexdigest()[:32]
    return CapabilitySid.derive(f"PersonAI.CommandProject.{digest}")


def ensure_project_grant(project: Path):
    """Grant the project read+write to its capability, once, and keep ``.git``
    read-only. Returns the capability."""
    from personai.security.sandbox_windows import SandboxError, _named_mutex
    project = project.resolve(strict=True)
    _refuse_links(project)
    capability = project_capability(project)
    sid = capability.sid_string
    with _lock, _named_mutex(_GRANT_MUTEX):
        if not _has_grant(project, sid, _PROJECT_RIGHTS):
            if not can_change_permissions(project):
                raise SandboxError("grant", f"当前用户不能修改项目目录的权限：{project}")
            result = _icacls(str(project), "/grant", f"*{sid}:{_PROJECT_RIGHTS}")
            if result.returncode != 0 or not _has_grant(project, sid, _PROJECT_RIGHTS):
                raise SandboxError("grant", f"项目目录授权失败：{project}")
        _protect_git(project, sid)
        state = _load_state()
        if _key(project) not in {_key(p) for p in state["projects"]}:
            state["projects"].append(str(project))
            _save_state(state)
    return capability


def _protect_git(project: Path, sid: str) -> None:
    """``.git`` keeps the capability's read access but loses write: inheritance
    is cut at ``.git`` (copying the other entries) and the capability's Modify
    is replaced by read+execute. Commands can still run ``git status``,
    ``git diff`` and ``git log``; committing stays with the user."""
    from personai.security.sandbox_windows import SandboxError
    git = project / ".git"
    if not git.is_dir() or git.is_symlink():
        return
    if _has_grant(git, sid, _READ_RIGHTS) and not _has_grant(git, sid, "(I)(OI)(CI)(M)"):
        return
    steps = (("/inheritance:d",), ("/remove:g", f"*{sid}", "/T", "/C"), ("/grant", f"*{sid}:{_READ_RIGHTS}"))
    for step in steps:
        if _icacls(str(git), *step).returncode != 0:
            raise SandboxError("grant", "无法把 .git 设为只读；命令没有执行。")


def revoke_project(project: Path | str) -> None:
    """Remove a project's standing grant (on request, or when it is gone)."""
    project = Path(project)
    capability = project_capability(project) if project.exists() else None
    if capability is not None:
        _icacls(str(project), "/remove", f"*{capability.sid_string}", "/T", "/C")
    state = _load_state()
    state["projects"] = [p for p in state["projects"] if _key(p) != _key(project)]
    _save_state(state)


def approve_toolchain(directory: Path) -> None:
    """Grant one toolchain directory read+execute to the fixed toolchain
    capability, and remember it. Refuses what the user cannot change the
    permissions of; never raises privileges."""
    from personai.security.sandbox_windows import CapabilitySid, SandboxError, _named_mutex
    directory = directory.resolve(strict=True)
    _refuse_links(directory)
    capability = CapabilitySid.derive(TOOLCHAIN_CAPABILITY)
    with _lock, _named_mutex(_GRANT_MUTEX):
        if not _has_grant(directory, capability.sid_string, _READ_RIGHTS):
            if not can_change_permissions(directory):
                raise SandboxError("grant", f"当前用户不能修改这个目录的权限（需要管理员）：{directory}")
            result = _icacls(str(directory), "/grant", f"*{capability.sid_string}:{_READ_RIGHTS}", "/T", "/C")
            if result.returncode != 0:
                raise SandboxError("grant", f"工具目录授权失败：{directory}")
        state = _load_state()
        if _key(directory) not in {_key(p) for p in state["toolchain"]}:
            state["toolchain"].append(str(directory))
            _save_state(state)


# --- the PowerShell wrapper ------------------------------------------------

# The command is parsed on its own (as in 0009), so nothing in it can close the
# wrapper. The project is mapped as a PowerShell drive first: inside an
# AppContainer, PowerShell cannot set its location to a plain path, and calling
# a program from there fails with "drive not found" (measured, 0021).
_WRAPPER = (
    "$ProgressPreference='SilentlyContinue'; "
    "$null = New-PSDrive -Name Project -PSProvider FileSystem -Root '{root}' -Scope Global; "
    "Set-Location -LiteralPath 'Project:\\{relative}'; "
    "$__c = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{payload}')); "
    "try {{ $__b = [ScriptBlock]::Create($__c) }} catch {{ [Console]::Out.WriteLine('{marker}'); "
    "[Console]::Out.WriteLine($_.Exception.Message); exit 9009 }} "
    "& $__b 2>&1 | Out-String -Stream -Width 200; exit $LASTEXITCODE"
)
PARSE_MARKER = "PERSONAI-COMMAND-PARSE-ERROR"


def command_line(command: str, project: Path, cwd: Path, nonce: str) -> str:
    payload = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    relative = str(cwd.relative_to(project)) if cwd != project else ""
    script = _WRAPPER.format(root=str(project).replace("'", "''"), relative=relative.replace("'", "''"),
                             payload=payload, marker=f"{PARSE_MARKER}-{nonce}")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return f'"{powershell_path()}" -NoProfile -NonInteractive -EncodedCommand {encoded}'


# The user-profile variables are kept so tools find their settings; the files
# behind them stay unreadable unless granted. Windows rewrites LOCALAPPDATA,
# TEMP and TMP to the container's own directory.
_ENVIRONMENT = (
    "SystemRoot", "WINDIR", "SystemDrive", "ComSpec", "PSModulePath", "USERPROFILE", "HOMEDRIVE",
    "HOMEPATH", "APPDATA", "LOCALAPPDATA", "ProgramData", "ProgramFiles", "ProgramFiles(x86)",
    "ProgramW6432", "CommonProgramFiles", "CommonProgramFiles(x86)", "CommonProgramW6432", "PUBLIC",
    "ALLUSERSPROFILE", "USERNAME", "USERDOMAIN", "COMPUTERNAME", "OS", "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS",
)


def environment(project: Path) -> dict[str, str]:
    from personai.security.job_process import environment_from
    env = environment_from(_ENVIRONMENT)
    readable = [*system_directories(), *approved_toolchain()]
    host = _host_path_entries()
    # One batched ACL query for the PATH entries the other checks cannot settle
    # cheaply; the comprehension below then answers from the cache.
    _cache_readable([d for d in host if not _inside(d, readable) and not _inside(d, [project])])
    # Keep the user's own PATH order for the directories the sandbox can use.
    ordered = [d for d in host
               if _inside(d, readable) or _inside(d, [project]) or open_to_app_packages(d)]
    for directory in readable:
        if not any(_key(directory) == _key(d) for d in ordered):
            ordered.append(directory)
    env["PATH"] = os.pathsep.join(str(d) for d in ordered)
    env["PATHEXT"] = os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
    return env


def loopback_exempt() -> bool:
    """True when the fixed container is exempt from the loopback block."""
    try:
        result = subprocess.run(["CheckNetIsolation", "LoopbackExempt", "-s"], capture_output=True,
                                encoding="utf-8", errors="replace", timeout=10, check=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return CONTAINER_NAME.casefold() in (result.stdout or "").casefold()


# --- running ------------------------------------------------------------------

def run(command: str, *, project: Path, cwd: Path, timeout: float, should_stop: Callable[[], bool],
        max_chars: int, nonce: str) -> CommandOutcome:
    """Run ``command`` in the sandbox and wait. Raises CommandSandboxError when
    it could not be started; never falls back to an unconfined process."""
    if os.name != "nt":
        raise CommandSandboxError("unavailable", "当前平台不支持沙箱命令。")
    from personai.security import sandbox_windows as sw
    from personai.security.job_process import _Collector
    try:
        project_cap = ensure_project_grant(project)
        caps = (project_cap, sw.CapabilitySid.derive(TOOLCHAIN_CAPABILITY),
                sw.CapabilitySid.well_known("internetClient", INTERNET_CLIENT_SID))
        profile = sw.SandboxProfile.open(CONTAINER_NAME, display="PersonAI command",
                                         description="PersonAI sandboxed command (decision 0021)")
    except sw.SandboxError as exc:
        raise CommandSandboxError(getattr(exc, "stage", "setup"), str(exc)) from exc
    try:
        proc = sw.SandboxedProcess(command_line(command, project, cwd, nonce), profile, cwd=project,
                                   env=environment(project), capabilities=caps, exact_env=True,
                                   merge_stderr=True, active_processes=MAX_PROCESSES,
                                   process_memory=MAX_PROCESS_MEMORY)
    except sw.SandboxError as exc:
        profile.close()
        raise CommandSandboxError(getattr(exc, "stage", "create"), str(exc)) from exc
    started = time.monotonic()
    collector = _Collector(max_chars)
    proc.stdin.close()

    def read() -> None:
        try:
            while True:
                chunk = proc.stdout.read1(65536) if hasattr(proc.stdout, "read1") else proc.stdout.read(65536)
                if not chunk:
                    return
                collector.add(chunk)
        except (OSError, ValueError):
            return
    reader = threading.Thread(target=read, name="command-sandbox-output", daemon=True)
    reader.start()
    reason, exit_code = "exit", None
    deadline = started + max(0.0, timeout)
    try:
        while not proc.wait(0.05):
            if should_stop():
                reason = "cancelled"
                break
            if time.monotonic() >= deadline:
                reason = "timeout"
                break
        if reason == "exit":
            exit_code = proc.poll()
    finally:
        # Every way out ends the whole Job, then the output is drained.
        proc.kill()
        reader.join(5)
        proc.terminate()
        profile.close()
    output, _ = collector.text(None)
    return CommandOutcome(reason=reason, exit_code=exit_code, output=output,
                          seconds=round(time.monotonic() - started, 3))

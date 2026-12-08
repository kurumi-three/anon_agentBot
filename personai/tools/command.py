"""run_command: platform shell execution with host-owned process lifecycle.

Replaces the former split between the AppContainer ``run_command`` and the
separate ``run_shell`` tool:

- Windows uses PowerShell inside a hidden Job Object. POSIX uses /bin/sh in
  a new process group. Both receive a sanitized environment and terminate their
  owned processes on timeout, cancellation and normal shell exit.
- Permission tiers follow DeepSeek Harness:
  * ``read-only`` (and ``pet`` / ``qq-owner`` sessions): asks for user
    confirmation before each command, binding the command text, resolved working
    directory and shell executable.
  * ``workspace-write``: runs directly without confirmation inside the session's
    workspace root (full access to PATH toolchains, localhost services and
    ``.git``); asks for confirmation if ``working_directory`` is outside the
    session workspace.
  * ``danger-full-access``: runs directly without confirmation in any existing
    local directory.
"""
from __future__ import annotations

import base64
import os
import secrets
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Optional

from .capabilities import ToolCapabilities
from .types import ToolResult, ToolSpec

NAME = "run_command"
TIMEOUT_SECONDS = 120
MAX_TIMEOUT_SECONDS = 600
OUTPUT_CHARS = 32000
FOREGROUND_WAIT_SECONDS = 10
_job_runner = ContextVar("command_job_runner", default=None)


@contextmanager
def bind_job_runner(runner):
    token = _job_runner.set(runner)
    try:
        yield
    finally:
        _job_runner.reset(token)


# Sanitized host environment passed to child commands: keeps system/toolchain
# paths and user profile locations, never PersonAI's own secrets or data dir.
ENVIRONMENT = (
    "SystemRoot", "WINDIR", "SystemDrive", "ComSpec", "PATHEXT", "PATH", "PSModulePath",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "ProgramData",
    "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "CommonProgramFiles",
    "CommonProgramFiles(x86)", "CommonProgramW6432", "PUBLIC", "ALLUSERSPROFILE", "TEMP", "TMP",
    "USERNAME", "USERDOMAIN", "COMPUTERNAME", "OS", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
)

POSIX_ENVIRONMENT = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ")
SHELL_NAME = "Windows PowerShell 5.1" if os.name == "nt" else "POSIX sh"
COMMAND_SYNTAX = "PowerShell" if os.name == "nt" else "POSIX sh"
PROCESS_SCOPE = "整个进程树" if os.name == "nt" else "命令进程组"

PARSE_MARKER = "PERSONAI-COMMAND-PARSE-ERROR"

# Fixed wrapper: parses the base64 UTF-16LE command via ScriptBlock::Create
# before executing anything so syntax errors never partially run and untrusted
# command text cannot close the wrapper.
_WRAPPER = (
    "$ProgressPreference='SilentlyContinue'; "
    "$global:LASTEXITCODE = 0; "
    "$__c = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{payload}')); "
    "try {{ $__b = [ScriptBlock]::Create($__c) }} catch {{ [Console]::Out.WriteLine('{marker}'); "
    "[Console]::Out.WriteLine($_.Exception.Message); exit 9009 }} "
    "try {{ & $__b 2>&1 | Out-String -Stream -Width 200 }} catch {{ "
    "$_ | Out-String -Stream -Width 200; exit 1 }}; "
    "exit ([int]$LASTEXITCODE)"
)

# The command and marker are positional arguments, never interpolated into this
# wrapper. Parse the whole script before executing it, including multiline input.
_POSIX_WRAPPER = r"""error=$(printf '%s\n' "$1" | /bin/sh -n 2>&1)
if [ "$?" -ne 0 ]; then
    printf '%s\n%s\n' "$2" "$error"
    exit 2
fi
exec /bin/sh -c -- "$1"
"""


DESCRIPTION = (
    f"用 {SHELL_NAME} 运行一条命令并返回输出（跑测试、构建、git 操作、安装依赖、"
    "执行自动化脚本等）。工作区可写（workspace-write）会话在项目目录内直接运行无需确认；"
    "完全访问（danger-full-access）会话在任意目录直接运行无需确认；只读（read-only）会话"
    f"或超出工作区目录时会先向用户请求一次确认。command 写一条完整的 {COMMAND_SYNTAX} 命令；"
    "working_directory 可选（相对会话工作区或已存在的绝对目录，省略时使用会话工作区）。"
    f"命令不能等待标准输入，默认运行时限 {TIMEOUT_SECONDS} 秒。"
    f"构建、安装或测试可用 timeout_seconds 指定更长时限，最多 {MAX_TIMEOUT_SECONDS} 秒。"
    f"超时或取消会自动结束{PROCESS_SCOPE}，输出最多 32000 字。"
    + ("已知 URL 可用 curl.exe 直接抓取，请设置连接和总超时。"
       "Write-Error 这类非终止错误不会让退出码变成非零，要看输出里的错误文字。"
       if os.name == "nt" else
       "已知 URL 可用 curl 直接抓取，请设置连接和总超时。使用 POSIX sh 语法，扩展 Bash 语法需显式调用 bash（须已安装）。")
)


def powershell_path() -> Path:
    """Windows PowerShell 5.1 under SystemRoot; never resolved from PATH."""
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    return Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def shell_path() -> Path:
    """Fixed platform shell, also bound into command approval resources."""
    return powershell_path() if os.name == "nt" else Path("/bin/sh")


def _session_policy() -> Optional[dict]:
    import importlib
    return importlib.import_module("personai.tools.file_sandbox").current_policy()


def project_root() -> Path:
    policy = _session_policy()
    if not policy or not policy.get("root"):
        raise ValueError("没有会话工作区")
    return Path(policy["root"]).resolve(strict=True)


def resolve_working_directory(args: dict, project: Optional[Path] = None) -> Path:
    """Resolve the real directory the command will run in."""
    raw = str(args.get("working_directory") or "").strip()
    if not raw:
        base = project or project_root()
        return base
    path = Path(raw)
    if not path.is_absolute():
        base = project or project_root()
        path = base / path
    resolved = path.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError("working_directory 不是目录")
    return resolved


def _marker(nonce: str) -> str:
    return f"{PARSE_MARKER}-{nonce}"


def command_line(command: str, nonce: str = "0" * 16) -> str | list[str]:
    if os.name != "nt":
        return [str(shell_path()), "-c", _POSIX_WRAPPER, "personai-command", command, _marker(nonce)]
    payload = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    script = _WRAPPER.format(payload=payload, marker=_marker(nonce))
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return f'"{powershell_path()}" -NoProfile -NonInteractive -EncodedCommand {encoded}'


def argument_error(args: dict) -> str:
    from personai.security.job_process import MAX_COMMAND_LINE_UNITS, command_line_units

    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        return "command 不能为空"
    if "\0" in command:
        return "command 不能包含空字符"
    if os.name == "nt" and command_line_units(command_line(command)) > MAX_COMMAND_LINE_UNITS:
        return "命令太长，超过 Windows 命令行上限；请拆成几条或写成脚本文件再执行"
    if os.name != "nt" and len(command.encode("utf-8")) > 100_000:
        return "命令太长，超过 POSIX 单参数长度上限；请拆成几条或写成脚本文件再执行"
    if "wait_seconds" in args:
        value = args["wait_seconds"]
        if type(value) is not int or not 0 <= value <= MAX_TIMEOUT_SECONDS:
            return f"wait_seconds 必须是 0 到 {MAX_TIMEOUT_SECONDS} 之间的整数"
        if _job_runner.get() is None:
            return "此会话未启用后台命令作业"
    if "timeout_seconds" in args:
        timeout = args["timeout_seconds"]
        if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
            return f"timeout_seconds 必须是 1 到 {MAX_TIMEOUT_SECONDS} 之间的整数"
    try:
        resolve_working_directory(args)
    except (OSError, ValueError) as exc:
        return f"工作目录不可用：{exc}"
    return ""


def command_resources(args: dict) -> tuple[tuple[str, str], ...]:
    """Host-resolved values bound into the approval decision."""
    return (
        (str(resolve_working_directory(args)), "command-cwd"),
        (str(shell_path()), "command-exe"),
    )


def needs_confirmation(session_id: str, args: dict) -> bool:
    """Decide whether this call requires per-call user confirmation."""
    from personai.security.capability_rules import classify
    import importlib

    kind = classify(session_id).kind
    if kind in ("pet", "qq-owner"):
        return True
    try:
        policy = importlib.import_module("personai.tools.file_sandbox").session_policy(session_id)
    except (OSError, ValueError):
        return True
    if not policy:
        return True
    mode = policy.get("mode")
    if mode == "danger-full-access":
        return False
    if mode == "workspace-write":
        from personai.common.scratch import ensure_session_scratch_dir

        try:
            project = Path(policy["root"]).resolve(strict=True)
            cwd = resolve_working_directory(args, project)
        except (OSError, ValueError):
            return True
        if cwd.is_relative_to(project):
            return False
        scratch_dir = ensure_session_scratch_dir(session_id)
        return not (scratch_dir is not None and cwd.is_relative_to(scratch_dir))
    return True


def confirmation_message(args: dict) -> str:
    command = str(args.get("command") or "")
    if len(command) > 2000:
        command = command[:2000] + f"\n…（已截断，共 {len(command)} 字符）"
    try:
        cwd = str(resolve_working_directory(args))
    except (OSError, ValueError) as exc:
        cwd = f"（不可用：{exc}）"
    timeout = args.get("timeout_seconds", TIMEOUT_SECONDS)
    wait = args.get("wait_seconds", FOREGROUND_WAIT_SECONDS)
    background = f"前台等待 {wait} 秒，之后命令可继续在本会话后台运行。\n" if _job_runner.get() else ""
    return (
        f"将以当前系统用户身份运行以下 {COMMAND_SYNTAX} 命令（执行后无法自动撤销，仅允许这一次）：\n"
        f"命令：\n{command}\n"
        f"工作目录：{cwd}\n"
        f"运行时限：{timeout} 秒\n"
        f"{background}Shell：{shell_path()}"
    )


def tool_run_command(args: dict, should_stop: Callable[[], bool]) -> ToolResult:
    from personai.platform_adapter.processes import run_unconfined
    from personai.security import job_process as jp

    problem = argument_error(args)
    if problem:
        return ToolResult(False, "", problem)
    refusal = _source_refusal()
    if refusal:
        return ToolResult(False, "", refusal)
    cwd = resolve_working_directory(args)
    timeout = args.get("timeout_seconds", TIMEOUT_SECONDS)
    nonce = secrets.token_hex(8)
    if os.name == "nt":
        env = jp.environment_from(ENVIRONMENT)
    else:
        env = {name: os.environ[name] for name in POSIX_ENVIRONMENT if os.environ.get(name)}
        env.setdefault("PATH", os.defpath)
    env["PYTHONIOENCODING"] = "utf-8"
    line = command_line(str(args["command"]), nonce)

    def launch(stopped, preview=None):
        outcome = run_unconfined(line, cwd=cwd, env=env, timeout=timeout, should_stop=stopped,
                                 max_chars=OUTPUT_CHARS, **({"on_output": preview} if preview else {}))
        result = _result(outcome, nonce, timeout)
        status = outcome.reason if outcome.reason != "exit" else "completed" if result.ok else "failed"
        return status, result

    try:
        runner = _job_runner.get()
        if runner is not None:
            from personai.platform_adapter.processes import command_output_sink
            return runner(launch, cwd=cwd, wait=args.get("wait_seconds", FOREGROUND_WAIT_SECONDS),
                          should_stop=should_stop, foreground_output=command_output_sink())
        return launch(should_stop)[1]
    except jp.JobProcessError as exc:
        return ToolResult(False, "", f"命令执行失败：{exc}")


def _result(outcome, nonce: str, timeout: float) -> ToolResult:
    if outcome.reason == "timeout":
        head = f"命令运行超过 {timeout} 秒，已结束{PROCESS_SCOPE}；不会自动重试。"
        return ToolResult(False, outcome.output, head + ("\n已有输出：\n" + outcome.output if outcome.output else ""))
    if outcome.reason == "cancelled":
        return ToolResult(False, outcome.output, f"命令已取消，已结束{PROCESS_SCOPE}。已经发生的操作不会撤销。")
    output = outcome.output
    marker = _marker(nonce)
    parse_code = 9009 if os.name == "nt" else 2
    if outcome.exit_code == parse_code and output.startswith(marker):
        return ToolResult(False, "", f"命令没有通过 {COMMAND_SYNTAX} 语法解析，什么也没有执行：\n" + output[len(marker):].strip())
    head = f"退出码：{outcome.exit_code}（用时 {outcome.seconds} 秒）"
    body = f"{head}\n{output}" if output else f"{head}\n（没有输出）"
    return ToolResult(outcome.exit_code == 0, body, "" if outcome.exit_code == 0 else body)


def _source_refusal() -> str:
    import importlib
    try:
        sid = importlib.import_module("personai.tools.file_sandbox").current_session_id()
    except Exception:  # noqa: BLE001
        return "没有会话；命令没有执行"
    allowed, label = command_source(sid)
    return "" if allowed else f"{label}；命令没有执行"


def command_source(session_id: str) -> tuple[bool, str]:
    """Check whether ``session_id`` may use ``run_command``."""
    from personai.security.capability_rules import allowed as rule
    import importlib

    allowed, label = rule("run_command", session_id)
    if not allowed:
        return False, label
    try:
        policy = importlib.import_module("personai.tools.file_sandbox").session_policy(session_id)
    except (OSError, ValueError):
        policy = None
    if policy and policy.get("network_blocked"):
        return False, "本会话已关闭联网，不能运行命令"
    return True, label


def command_spec() -> ToolSpec:
    return ToolSpec(
        name=NAME,
        description=DESCRIPTION,
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": f"一条完整的 {COMMAND_SYNTAX} 命令"},
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_TIMEOUT_SECONDS,
                    "default": TIMEOUT_SECONDS,
                    "description": "可选运行时限（秒），适用于构建、安装依赖或长时间测试",
                },
                "working_directory": {
                    "type": "string",
                    "description": "可选：相对会话工作区或已存在的绝对目录；省略时用会话工作区",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        handler=lambda args: tool_run_command(args, lambda: False),
        cancellable_handler=tool_run_command,
        argument_error=argument_error,
        confirmation_message=confirmation_message,
        requires_confirmation=False,
        risk="medium",
        capabilities=ToolCapabilities(process=True, network=True),
        untrusted_output=True,
        display_name=f"{COMMAND_SYNTAX} 命令",
    )


_SPEC: Optional[ToolSpec] = None


def builtin_command_spec() -> ToolSpec:
    global _SPEC
    if _SPEC is None:
        _SPEC = command_spec()
    return _SPEC


def maybe_register_command_tool(registry: Any) -> None:
    """Register the platform shell; channel and session policies govern access."""
    if os.name not in ("nt", "posix"):
        return
    spec = builtin_command_spec()
    _register_policy(spec)
    registry.register(spec, replace=True)


@lru_cache(maxsize=1)
def job_command_spec() -> ToolSpec:
    from dataclasses import replace

    base = builtin_command_spec()
    wait_parameter = {"type": "integer", "minimum": 0, "maximum": MAX_TIMEOUT_SECONDS,
                      "default": FOREGROUND_WAIT_SECONDS,
                      "description": "前台等待秒数。0 立即返回作业 ID，达到等待时间的命令在后台继续运行。"}
    parameters = {**base.parameters, "properties": {**base.parameters["properties"], "wait_seconds": wait_parameter}}
    spec = replace(base, parameters=parameters, description=base.description +
                   " 默认前台等待 10 秒，超出等待时间返回后台作业 ID。用 job_output 查询，job_kill 停止。")
    _register_policy(spec)
    return spec


def _register_policy(spec: ToolSpec) -> None:
    import importlib
    engine = importlib.import_module("personai.tools.policy_engine")
    engine.register_command_process_tool(engine.CommandProcessTool(
        spec=spec,
        source=command_source,
        bound_resources=command_resources,
        requires_confirmation=needs_confirmation,
    ))

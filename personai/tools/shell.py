"""The owner shell: run one PowerShell 5.1 command (decision 0009).

Off unless ``tools.shell.enabled`` is true; the model cannot switch it on.
Every call needs the owner's confirmation and runs only once per approval.

What decides, and where:

- Which sessions may use it: ``security.execution.owner_shell_source`` (host
  records only), reached through ``PolicyEngine``'s owner process tool hook.
  Checked before any confirmation appears, and again at execution time.
- What was approved is what runs: the command, the resolved working directory
  and the shell path are all part of the approval. The command is a model
  argument (in the argument fingerprint); the working directory and shell path
  are resolved by the host (``shell_resources``) and carried as the decision's
  resources. ``PolicyEngine`` re-evaluates at execution, so a change in any of
  them invalidates the approval; each approval is consumed once.
- Network-blocked sessions refuse it: the tool declares network capability.
- Output is untrusted external content.

PowerShell details (measured on Windows PowerShell 5.1, see 0009): the
command is passed with ``-EncodedCommand``; the host wraps it in a fixed shell
that parses the command on its own (so text in the command cannot close the
wrapper), turns error records and progress into plain text, and returns the
native exit code. Output is decoded with this machine's OEM code page.
"""
from __future__ import annotations

import base64
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .capabilities import ToolCapabilities
from .types import ToolResult, ToolSpec

NAME = "run_shell"
TIMEOUT_SECONDS = 60
OUTPUT_CHARS = 32000

# Kept from the user's environment; nothing else is passed (0009).
ENVIRONMENT = (
    "SystemRoot", "WINDIR", "SystemDrive", "ComSpec", "PATHEXT", "PATH", "PSModulePath",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "ProgramData",
    "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "CommonProgramFiles",
    "CommonProgramFiles(x86)", "CommonProgramW6432", "PUBLIC", "ALLUSERSPROFILE", "TEMP", "TMP",
    "USERNAME", "USERDOMAIN", "COMPUTERNAME", "OS", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
)

# First output line when the command does not parse: nothing ran. A fresh
# nonce is appended per run (see command_line).
_PARSE_MARKER = "PERSONAI-SHELL-PARSE-ERROR"

# The fixed wrapper. {payload} is the command, base64 of its UTF-16LE bytes. It
# is parsed on its own with ScriptBlock::Create, so nothing in it can close the
# wrapper; a parse error stops before anything runs (marker line, exit 9009).
_WRAPPER = (
    "$ProgressPreference='SilentlyContinue'; "
    "$__c = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{payload}')); "
    "try {{ $__b = [ScriptBlock]::Create($__c) }} catch {{ [Console]::Out.WriteLine('{marker}'); "
    "[Console]::Out.WriteLine($_.Exception.Message); exit 9009 }} "
    "& $__b 2>&1 | Out-String -Stream -Width 200; exit $LASTEXITCODE"
)

DESCRIPTION = (
    "在本机用 Windows PowerShell 5.1 执行一条命令并返回输出。命令以当前系统用户身份运行，"
    "可以读写该用户能访问的所有文件、可以联网，执行后无法撤销；每条命令都要用户确认。"
    "只在用户明确要求运行命令、或确实需要命令才能完成时使用；能用其他工具就不要用它。"
    "command 写一条完整的 PowerShell 命令；working_directory 可选，须为已存在的绝对路径，"
    "省略时用会话工作区。命令不能等待输入。最长运行 60 秒，输出合计最多 32000 字，"
    "错误输出会并入结果。Write-Error 这类非终止错误不会让退出码变成非零，要看输出里的错误文字。"
)


@dataclass(frozen=True)
class ShellConfig:
    enabled: bool = False


def load_shell_config(cfg: Optional[dict] = None) -> ShellConfig:
    """``tools.shell.enabled``; off when missing. Set by hand in app-config.json
    (first version: no admin page field). Kept by 0020: unisolated execution."""
    from personai.config import load_app_config

    root = cfg if isinstance(cfg, dict) else load_app_config()
    tools = root.get("tools") if isinstance(root, dict) else None
    section = tools.get("shell") if isinstance(tools, dict) else None
    return ShellConfig(enabled=isinstance(section, dict) and section.get("enabled") is True)


def shell_path() -> Path:
    """Windows PowerShell 5.1, from SystemRoot; never looked up on PATH."""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def _session_root() -> Optional[str]:
    """The session workspace root, read through the policy engine's world so
    this module stays outside the tools/agent import cycle."""
    import importlib

    policy = importlib.import_module("personai.tools.file_sandbox").current_policy()
    return str(policy["root"]) if policy else None


def resolve_working_directory(args: dict, *, session_root: Optional[Callable[[], Optional[str]]] = None) -> Path:
    """The directory the command runs in, as the real path. The session
    workspace when none is given; otherwise an existing absolute directory."""
    raw = str(args.get("working_directory") or "").strip()
    if not raw:
        raw = (session_root or _session_root)() or ""
        if not raw:
            raise ValueError("没有会话工作区，请给出 working_directory")
    path = Path(raw)
    if not path.is_absolute():
        raise ValueError("working_directory 必须是绝对路径")
    resolved = path.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError("working_directory 不是目录")
    return resolved


def _marker(nonce: str) -> str:
    return f"{_PARSE_MARKER}-{nonce}"


def command_line(command: str, nonce: str = "0" * 16) -> str:
    """The exact command line handed to CreateProcessW. ``nonce`` (16 hex
    digits, fresh per run) keeps the command from faking the parse-error line;
    its length is fixed, so the length check does not depend on it."""
    payload = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    script = _WRAPPER.format(payload=payload, marker=_marker(nonce))
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return f'"{shell_path()}" -NoProfile -NonInteractive -EncodedCommand {encoded}'


def argument_error(args: dict) -> str:
    """Refuse before any confirmation: empty, too long, or a bad directory."""
    from personai.security.job_process import MAX_COMMAND_LINE_UNITS, command_line_units

    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        return "command 不能为空"
    if "\0" in command:
        return "command 不能包含空字符"
    if command_line_units(command_line(command)) > MAX_COMMAND_LINE_UNITS:
        return "命令太长，超过 Windows 命令行上限；请拆成几条或写成脚本文件再执行"
    try:
        resolve_working_directory(args)
    except (OSError, ValueError) as exc:
        return f"工作目录不可用：{exc}"
    return ""


def shell_resources(args: dict) -> tuple[tuple[str, str], ...]:
    """What the approval binds besides the command: (path, kind) pairs the
    policy engine records in the decision, re-resolved at execution time."""
    return ((str(resolve_working_directory(args)), "shell-cwd"), (str(shell_path()), "shell-exe"))


def confirmation_message(args: dict) -> str:
    command = str(args.get("command") or "")
    try:
        cwd = str(resolve_working_directory(args))
    except (OSError, ValueError) as exc:
        cwd = f"（不可用：{exc}）"
    return (
        "这条命令将以你的系统用户身份运行：可以读写你能访问的所有文件、可以联网，执行后无法撤销。"
        "会话的工作区和只读设置只约束 PersonAI 自己的文件工具，不约束这条命令；"
        "PersonAI 也无法追踪命令内部的文件与网络访问。\n"
        f"命令：\n{command}\n"
        f"工作目录：{cwd}\n"
        f"Shell：{shell_path()}\n"
        "最长 60 秒，错误输出会并入结果。仅允许这一次。"
    )


def run_shell(args: dict, should_stop: Callable[[], bool]) -> ToolResult:
    from personai.platform_adapter.processes import run_unconfined
    from personai.security import job_process as jp

    command = str(args.get("command") or "")
    problem = argument_error(args)
    if problem:
        return ToolResult(False, "", problem)
    nonce = secrets.token_hex(8)
    try:
        outcome = run_unconfined(command_line(command, nonce), cwd=resolve_working_directory(args),
                                 env=jp.environment_from(ENVIRONMENT), timeout=TIMEOUT_SECONDS,
                                 should_stop=should_stop, max_chars=OUTPUT_CHARS)
    except jp.JobProcessError as exc:
        return ToolResult(False, "", f"命令没有执行：{exc}")
    if outcome.reason == "timeout":
        head = f"命令运行超过 {TIMEOUT_SECONDS} 秒，已结束整个进程树；不会自动重试。"
        return ToolResult(False, outcome.output, head + ("\n已有输出：\n" + outcome.output if outcome.output else ""))
    if outcome.reason == "cancelled":
        return ToolResult(False, outcome.output, "命令已取消，已结束整个进程树。已经发生的操作不会撤销。")
    output = outcome.output
    if outcome.exit_code == 9009 and output.startswith(_marker(nonce)):
        detail = output[len(_marker(nonce)):].strip()
        return ToolResult(False, "", "命令没有通过 PowerShell 语法解析，什么也没有执行：\n" + detail)
    head = f"退出码：{outcome.exit_code}（用时 {outcome.seconds} 秒）"
    body = f"{head}\n{output}" if output else f"{head}\n（没有输出）"
    return ToolResult(outcome.exit_code == 0, body, "" if outcome.exit_code == 0 else body)


def shell_spec() -> ToolSpec:
    return ToolSpec(
        name=NAME,
        description=DESCRIPTION,
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "一条完整的 PowerShell 命令"},
                "working_directory": {"type": "string",
                                      "description": "可选：已存在的绝对路径；省略时用会话工作区"},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        handler=lambda args: run_shell(args, lambda: False),
        cancellable_handler=run_shell,
        argument_error=argument_error,
        confirmation_message=confirmation_message,
        requires_confirmation=True,
        strong_confirmation=True,
        risk="high",
        capabilities=ToolCapabilities(process=True, network=True),
        untrusted_output=True,
        display_name="PowerShell 命令",
    )


_SPEC: Optional[ToolSpec] = None


def builtin_shell_spec() -> ToolSpec:
    """The one shell spec object. The policy engine lifts the process refusal
    only for this exact object, never for another tool with the same name."""
    global _SPEC
    if _SPEC is None:
        _SPEC = shell_spec()
    return _SPEC


def is_builtin_shell(spec: Any) -> bool:
    return spec is not None and spec is _SPEC


def maybe_register_shell_tool(registry: Any) -> None:
    if os.name != "nt" or not load_shell_config().enabled:
        return
    import importlib

    engine = importlib.import_module("personai.tools.policy_engine")
    spec = builtin_shell_spec()
    engine.register_owner_process_tool(engine.OwnerProcessTool(
        spec=spec, enabled=lambda: load_shell_config().enabled, bound_resources=shell_resources))
    registry.register(spec, replace=True)

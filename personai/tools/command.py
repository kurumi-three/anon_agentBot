"""run_command: one PowerShell command in the session's project, sandboxed (0021).

The pet space's command tool. The command runs in an AppContainer
(``security.command_sandbox``): it can read and write the session's project,
run approved toolchains and reach the internet, and cannot read the user's
other files or write outside the project. So a ``workspace-write`` session runs
it without asking, as DeepSeek Harness does with its sandboxed shell. Anything
the sandbox refuses goes through ``run_shell`` (0009), confirmed each time.

Who: the same sessions as ``write_file`` / ``edit_file`` (0019,
``editing_source``), and only at ``workspace-write``. Turn assembly leaves it
out elsewhere; the policy engine refuses again at execution.

Toolchains: the programs a command names are found on the user's PATH. A
directory the sandbox cannot read yet is asked about once (the confirmation
card names it); approved directories are remembered. A directory the user
cannot change the permissions of is never granted by raising privileges.
"""
from __future__ import annotations

import os
import secrets
import subprocess
from pathlib import Path
from typing import Any, Callable, Optional

from .capabilities import ToolCapabilities
from .types import ToolResult, ToolSpec

NAME = "run_command"
TIMEOUT_SECONDS = 120
OUTPUT_CHARS = 32000

DESCRIPTION = (
    "在会话的项目目录里用 Windows PowerShell 5.1 运行一条命令（跑测试、构建、查看 git 状态、"
    "安装依赖等）。命令在沙箱里运行：可以读写这个项目、可以联网、可以用用户批准过的工具"
    "（python、node、git 等），不能读写项目以外的文件，项目的 .git 只读（不能提交）。"
    "工作区可写的会话直接运行，不用确认。沙箱拦下的操作（改项目外的文件、git commit 等）"
    "请改用 run_shell，那个每次都要用户确认。command 写一条完整的 PowerShell 命令；"
    "working_directory 可选，须在项目目录内。命令不能等待输入，最长运行 120 秒，输出最多 32000 字。"
    "Write-Error 这类非终止错误不会让退出码变成非零，要看输出里的错误文字。"
)


def _session_policy() -> Optional[dict]:
    import importlib
    return importlib.import_module("personai.tools.file_sandbox").current_policy()


def project_root() -> Path:
    policy = _session_policy()
    if not policy:
        raise ValueError("没有会话工作区")
    return Path(policy["root"]).resolve(strict=True)


def resolve_working_directory(args: dict, project: Optional[Path] = None) -> Path:
    project = project or project_root()
    raw = str(args.get("working_directory") or "").strip()
    if not raw:
        return project
    path = Path(raw)
    if not path.is_absolute():
        path = project / path
    resolved = path.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError("working_directory 不是目录")
    try:
        resolved.relative_to(project)
    except ValueError:
        raise ValueError("working_directory 必须在项目目录内") from None
    return resolved


# --- which programs does the command name? --------------------------------

_TOKENIZER = (
    "$e=$null; $t=[Management.Automation.PSParser]::Tokenize([Console]::In.ReadToEnd(), [ref]$e); "
    "$t | Where-Object { $_.Type -eq 'Command' } | ForEach-Object { $_.Content }"
)


def named_programs(command: str) -> list[str]:
    """Command names in ``command``, from PowerShell's own tokenizer (run on
    the host, as a parser only). Cmdlets, aliases and paths are dropped later
    because they do not resolve to a program on PATH."""
    from personai.security.command_sandbox import powershell_path
    try:
        result = subprocess.run([str(powershell_path()), "-NoProfile", "-NonInteractive", "-Command", _TOKENIZER],
                                input=command, capture_output=True, encoding="utf-8", errors="replace",
                                timeout=15, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return []
    names = []
    for line in (result.stdout or "").splitlines():
        name = line.strip()
        if name and name not in names:
            names.append(name)
    return names


def missing_toolchain(args: dict) -> list[Path]:
    """Toolchain directories this command needs that are not approved yet."""
    from personai.security.command_sandbox import needed_directories
    try:
        project = project_root()
    except (OSError, ValueError):
        return []
    return needed_directories(named_programs(str(args.get("command") or "")), project)


# --- preflight, confirmation and running --------------------------------------

def argument_error(args: dict) -> str:
    from personai.security.job_process import MAX_COMMAND_LINE_UNITS, command_line_units
    from personai.security.command_sandbox import command_line
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        return "command 不能为空"
    if "\0" in command:
        return "command 不能包含空字符"
    try:
        project = project_root()
        cwd = resolve_working_directory(args, project)
    except (OSError, ValueError) as exc:
        return f"工作目录不可用：{exc}"
    if command_line_units(command_line(command, project, cwd, "0" * 16)) > MAX_COMMAND_LINE_UNITS:
        return "命令太长，超过 Windows 命令行上限；请拆成几条或写成脚本文件再执行"
    blocked = _blocked_directories(missing_toolchain(args))
    if blocked:
        # Refused before any card: approving could not make it work.
        from personai.security.command_sandbox import admin_grant_command
        names = "、".join(str(d) for d in blocked)
        steps = "\n".join(admin_grant_command(d) for d in blocked)
        return (f"沙箱读不到 {names}，当前用户也不能修改这个目录的权限（需要管理员），命令没有执行。"
                "PersonAI 不会自动提权。可以改用 run_shell（每次确认、不隔离），"
                f"或请用户用管理员身份运行一次下面的命令，之后沙箱就能用这个目录：\n{steps}")
    return ""


def _blocked_directories(directories: list[Path]) -> list[Path]:
    from personai.security.command_sandbox import can_change_permissions
    return [d for d in directories if not can_change_permissions(d)]


def confirmation_message(args: dict) -> str:
    needed = missing_toolchain(args)
    command = str(args.get("command") or "")
    if not needed:
        return f"在沙箱里运行这条命令：\n{command}"
    lines = "\n".join(f"- {d}" for d in needed)
    return (
        "这条命令要用到沙箱还不能读取的程序目录。允许后，沙箱里的命令以后都可以读取并运行这些目录里的程序"
        "（只读，不能修改）；会给这些目录加一条只读权限，PersonAI 卸载后仍在。\n"
        f"{lines}\n命令：\n{command}"
    )


def tool_run_command(args: dict, should_stop: Callable[[], bool]) -> ToolResult:
    from personai.security import command_sandbox as cs
    problem = argument_error(args)
    if problem:
        return ToolResult(False, "", problem)
    refusal = _source_refusal()
    if refusal:
        return ToolResult(False, "", refusal)
    needed = missing_toolchain(args)
    try:
        for directory in needed:
            # The approval of this call (the confirmation card) named these.
            cs.approve_toolchain(directory)
    except Exception as exc:  # noqa: BLE001
        return ToolResult(False, "", f"命令没有执行：工具目录授权失败：{exc}")
    project = project_root()
    cwd = resolve_working_directory(args, project)
    nonce = secrets.token_hex(8)
    try:
        outcome = cs.run(str(args["command"]), project=project, cwd=cwd, timeout=TIMEOUT_SECONDS,
                         should_stop=should_stop, max_chars=OUTPUT_CHARS, nonce=nonce)
    except cs.CommandSandboxError as exc:
        return ToolResult(False, "", f"沙箱没有启动，命令没有执行（不会改用不隔离的方式）：{exc}")
    return _result(outcome, nonce)


_DENIAL_SIGNS = ("拒绝访问", "access is denied", "access to the path", "permission denied",
                 "unauthorizedaccess", "访问被拒绝")
_LOOPBACK_SIGNS = ("127.0.0.1", "localhost", "::1", "econnrefused", "actively refused", "积极拒绝",
                   "以一种访问权限不允许的方式", "forbidden by its access permissions")


def _hints(output: str) -> str:
    text = output.casefold()
    hints = []
    if any(sign in text for sign in _DENIAL_SIGNS):
        hints.append("[沙箱：输出里有“拒绝访问”。项目外的文件、.git 写入（提交）和未授权目录在沙箱里不可用；"
                     "确实需要时改用 run_shell，由用户逐条确认。]")
    if any(sign in text for sign in _LOOPBACK_SIGNS):
        from personai.security.command_sandbox import LOOPBACK_EXEMPT_COMMAND, loopback_exempt
        if not loopback_exempt():
            hints.append("[沙箱：本机服务（127.0.0.1、localhost）默认连不上。需要连本机数据库等服务时，"
                         f"请用户用管理员身份运行一次：{LOOPBACK_EXEMPT_COMMAND}；PersonAI 不会自动提权。]")
    return ("\n" + "\n".join(hints)) if hints else ""


def _result(outcome, nonce: str) -> ToolResult:
    from personai.security.command_sandbox import PARSE_MARKER
    if outcome.reason == "timeout":
        head = f"命令运行超过 {TIMEOUT_SECONDS} 秒，已结束整个进程树；不会自动重试。"
        return ToolResult(False, outcome.output, head + ("\n已有输出：\n" + outcome.output if outcome.output else ""))
    if outcome.reason == "cancelled":
        return ToolResult(False, outcome.output, "命令已取消，已结束整个进程树。已经发生的操作不会撤销。")
    output = outcome.output
    marker = f"{PARSE_MARKER}-{nonce}"
    if outcome.exit_code == 9009 and output.startswith(marker):
        return ToolResult(False, "", "命令没有通过 PowerShell 语法解析，什么也没有执行：\n" + output[len(marker):].strip())
    head = f"退出码：{outcome.exit_code}（用时 {outcome.seconds} 秒，沙箱内运行）"
    body = (f"{head}\n{output}" if output else f"{head}\n（没有输出）") + _hints(output)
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
    """0021: the 0019 sessions, at workspace-write only, and not network-blocked.
    The session rule is the one table in ``capability_rules`` (0022)."""
    from personai.security.capability_rules import allowed as rule
    import importlib
    allowed, label = rule("confined_command", session_id)
    if not allowed:
        return False, label
    try:
        policy = importlib.import_module("personai.tools.file_sandbox").session_policy(session_id)
    except (OSError, ValueError):
        policy = None
    if not policy or policy.get("mode") != "workspace-write":
        return False, "只有“工作区可写”的会话能运行沙箱命令"
    if policy.get("network_blocked"):
        return False, "本会话已关闭联网，不能运行沙箱命令"
    return True, label


def command_spec() -> ToolSpec:
    return ToolSpec(
        name=NAME,
        description=DESCRIPTION,
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "一条完整的 PowerShell 命令"},
                "working_directory": {"type": "string",
                                      "description": "可选：项目目录内的目录（绝对或相对项目）；省略时用项目目录"},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        handler=lambda args: tool_run_command(args, lambda: False),
        cancellable_handler=tool_run_command,
        argument_error=argument_error,
        confirmation_message=confirmation_message,
        # Confirmation only when a toolchain directory must be approved, or
        # after suspected injection; see the policy engine's sandboxed hook.
        requires_confirmation=False,
        risk="medium",
        capabilities=ToolCapabilities(process=True, network=True),
        untrusted_output=True,
        display_name="沙箱命令",
    )


_SPEC: Optional[ToolSpec] = None


def builtin_command_spec() -> ToolSpec:
    global _SPEC
    if _SPEC is None:
        _SPEC = command_spec()
    return _SPEC


def maybe_register_command_tool(registry: Any) -> None:
    """Registered on Windows; channel tables and command_source narrow who
    sees it (0020: no switch)."""
    if os.name != "nt":
        return
    import importlib
    engine = importlib.import_module("personai.tools.policy_engine")
    spec = builtin_command_spec()
    engine.register_sandboxed_process_tool(engine.SandboxedProcessTool(
        spec=spec, source=command_source, toolchain=missing_toolchain))
    registry.register(spec, replace=True)

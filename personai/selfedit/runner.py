"""Headless 调用外部编码 CLI(claude)在 worktree 里改代码。

约束:只授予 Edit/Write/Read/Glob/Grep,不给 Bash → CLI 无法跑命令、
commit、push 或装依赖;-p 模式下未授权的工具请求会被自动拒绝。
prompt 走 stdin,避开 Windows .cmd 参数转义与命令行长度限制。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..log import get_logger

_log = get_logger("selfedit.runner")

_ALLOWED_TOOLS = ["Edit", "Write", "Read", "Glob", "Grep"]

_PROMPT_TEMPLATE = """你在一个隔离的 git worktree 里修改 personAi 项目的代码。任务:

{task}

规则:
- 只修改完成任务必需的文件,保持项目原有代码风格与注释语言。
- 你没有 Bash 权限:不要尝试运行命令、测试、commit 或 push。
- 改完即结束,不要提问、不要等待确认。
"""


@dataclass
class RunnerResult:
    ok: bool
    summary: str = ""
    error: str = ""
    returncode: int = 0
    duration_s: float = 0.0
    raw_stdout: str = ""
    raw_stderr: str = ""


def find_cli(explicit: str = "") -> Optional[str]:
    """定位 claude CLI。npm 的 .ps1 shim 无法被 CreateProcess 执行,优先 .cmd。"""
    if explicit:
        p = Path(explicit)
        return str(p) if p.exists() else None
    path = shutil.which("claude.cmd") or shutil.which("claude")
    if path and path.lower().endswith(".ps1"):
        sibling = Path(path).with_suffix(".cmd")
        return str(sibling) if sibling.exists() else None
    return path


def run_coding_cli(
    worktree: Path | str,
    task: str,
    *,
    cli_path: str = "",
    timeout_s: int = 600,
) -> RunnerResult:
    """在 worktree 里跑一次编码任务,返回结构化结果;绝不抛异常。"""
    cli = find_cli(cli_path)
    if not cli:
        return RunnerResult(ok=False, error="找不到 claude CLI(可在 tools.selfEdit.cliPath 指定)")
    prompt = _PROMPT_TEMPLATE.format(task=str(task or "").strip())
    argv = [cli, "-p", "--output-format", "json", "--allowedTools", *_ALLOWED_TOOLS]
    start = time.monotonic()
    _log.info("selfedit CLI start: %s (timeout=%ss)", cli, timeout_s)
    try:
        proc = subprocess.run(
            argv,
            cwd=str(worktree),
            input=prompt.encode("utf-8"),
            capture_output=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return RunnerResult(
            ok=False,
            error=f"编码 CLI 超时({timeout_s}s),已终止",
            duration_s=time.monotonic() - start,
        )
    except OSError as exc:
        return RunnerResult(
            ok=False,
            error=f"启动编码 CLI 失败: {exc}",
            duration_s=time.monotonic() - start,
        )
    duration = time.monotonic() - start
    stdout = (proc.stdout or b"").decode("utf-8", "replace")
    stderr = (proc.stderr or b"").decode("utf-8", "replace")
    summary, is_error = _parse_result(stdout)
    ok = proc.returncode == 0 and not is_error
    error = "" if ok else (summary or stderr.strip()[:400] or f"CLI 退出码 {proc.returncode}")
    _log.info("selfedit CLI done: ok=%s rc=%s %.1fs", ok, proc.returncode, duration)
    return RunnerResult(
        ok=ok,
        summary=summary,
        error=error,
        returncode=proc.returncode,
        duration_s=duration,
        raw_stdout=stdout[-8000:],
        raw_stderr=stderr[-2000:],
    )


def _parse_result(stdout: str) -> tuple[str, bool]:
    """解析 --output-format json 的结果信封;解析失败退回原文摘要。"""
    text = stdout.strip()
    if not text:
        return "", False
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text[-1500:], False
    if isinstance(data, dict):
        summary = str(data.get("result") or "")
        return (summary[-1500:] if summary else ""), bool(data.get("is_error"))
    return text[-1500:], False

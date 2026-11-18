"""Process capability: the only place tools start a process (decision 0022).

- ``run_unconfined``  the owner shell's process, owned by a Job (0009); not
  isolated, the policy engine has already asked the user.
- ``run_confined``    the sandboxed command (0021): an AppContainer and a Job.
- ``tokenize_powershell``  PowerShell's own parser, run on the host to find
  the program names a command uses; it parses, it does not execute.

The isolation runtime (``personai.security.sandbox_windows`` and friends)
stays where it is; this module is the seam tools call.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable, Mapping

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_TOKENIZER = (
    "$e=$null; $t=[Management.Automation.PSParser]::Tokenize([Console]::In.ReadToEnd(), [ref]$e); "
    "$t | Where-Object { $_.Type -eq 'Command' } | ForEach-Object { $_.Content }"
)


def tokenize_powershell(powershell: Path, command: str, *, timeout: float = 15) -> list[str]:
    """Command names in ``command`` by PowerShell's tokenizer, in order,
    without repeats; empty when PowerShell cannot be run."""
    try:
        result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", _TOKENIZER],
                                input=command, capture_output=True, encoding="utf-8", errors="replace",
                                timeout=timeout, check=False, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    names: list[str] = []
    for line in (result.stdout or "").splitlines():
        name = line.strip()
        if name and name not in names:
            names.append(name)
    return names


def run_unconfined(command_line: str, *, cwd: Path | str, env: Mapping[str, str], timeout: float,
                   should_stop: Callable[[], bool], max_chars: int):
    """The owner shell's process (0009): a Job owns it, nothing isolates it."""
    from personai.security import job_process
    return job_process.run(command_line, cwd=cwd, env=env, timeout=timeout,
                           should_stop=should_stop, max_chars=max_chars)


def run_confined(command: str, *, project: Path, cwd: Path, timeout: float, should_stop: Callable[[], bool],
                 max_chars: int, nonce: str):
    """The sandboxed command (0021): an AppContainer and a Job."""
    from personai.security import command_sandbox
    return command_sandbox.run(command, project=project, cwd=cwd, timeout=timeout,
                               should_stop=should_stop, max_chars=max_chars, nonce=nonce)

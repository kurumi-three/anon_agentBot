"""Process capability: the only place tools start a process (decision 0022).

Tools run commands through ``run_unconfined`` with a sanitized environment.
Windows owns children in a Job Object, POSIX in a new process group. Session
permission tiers are enforced by ``PolicyEngine`` before launch.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
from typing import Callable, Mapping, Sequence


_output_sink: ContextVar[Callable[[str], None] | None] = ContextVar("command_output_sink", default=None)


@contextmanager
def report_command_output(sink: Callable[[str], None]):
    """Scope the live output sink to the owning tool execution."""
    token = _output_sink.set(sink)
    try:
        yield
    finally:
        _output_sink.reset(token)


def command_output_sink():
    return _output_sink.get()


def run_unconfined(command_line: str | Sequence[str], *, cwd: Path | str, env: Mapping[str, str], timeout: float,
                   should_stop: Callable[[], bool], max_chars: int, on_output=None):
    """Run one command using the platform's process ownership mechanism."""
    if os.name == "posix":
        from personai.security import posix_process
        runner = posix_process.run
    else:
        from personai.security import job_process
        runner = job_process.run
    return runner(command_line, cwd=cwd, env=env, timeout=timeout,
                  should_stop=should_stop, max_chars=max_chars, on_output=on_output or _output_sink.get())

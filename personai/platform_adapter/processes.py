"""Process capability: the only place tools start a process (decision 0022).

Tools run commands through ``run_unconfined`` (owned by a Windows Job Object so
timeouts, cancellations and exits terminate the entire child process tree with
``CREATE_NO_WINDOW`` and an explicit sanitized environment). Session permission
tiers are enforced by ``PolicyEngine`` before launch.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Callable, Mapping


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


def run_unconfined(command_line: str, *, cwd: Path | str, env: Mapping[str, str], timeout: float,
                   should_stop: Callable[[], bool], max_chars: int, on_output=None):
    """Run one command owned by a Job Object with an explicit environment."""
    from personai.security import job_process
    return job_process.run(command_line, cwd=cwd, env=env, timeout=timeout,
                           should_stop=should_stop, max_chars=max_chars, on_output=on_output or _output_sink.get())

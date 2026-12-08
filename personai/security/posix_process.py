"""Run shell argv in a POSIX process group owned by this call.

Commands run as the current user with an explicit environment. The group is
killed on exit, timeout, cancellation or host-side exceptions. A child that
explicitly creates its own session can escape it. Abrupt host termination also
requires container/service lifecycle cleanup. Process groups provide lifecycle
management, not filesystem or network isolation.
"""
from __future__ import annotations

import os
import selectors
import signal
import subprocess
import time
from pathlib import Path
from typing import Callable, Mapping, Sequence

from .job_process import JobProcessError, OutputCollector, ProcessOutcome, decode_output


def _read_ready(selector, collector: OutputCollector, timeout: float) -> None:
    """Drain a bounded batch so continuous output cannot starve cancellation."""
    for key, _events in selector.select(timeout):
        for _ in range(16):
            try:
                chunk = os.read(key.fd, 65536)
            except BlockingIOError:
                break
            if not chunk:
                selector.unregister(key.fileobj)
                break
            collector.add(chunk)


def _has_exited_without_reap(process: subprocess.Popen) -> tuple[bool, int | None]:
    """Check whether ``process`` has exited without reaping its PID when `waitid` is available.

    Keeping the zombie leader unreaped until `_terminate_group` runs `os.killpg`
    prevents the OS from reassigning the leader PID to an unrelated process group.
    """
    waitid = getattr(os, "waitid", None)
    if waitid is not None and isinstance(process, subprocess.Popen):
        try:
            info = waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            return True, process.poll()
        return info is not None, None
    code = process.poll()
    return code is not None, code


def _terminate_group(process: subprocess.Popen) -> int | None:
    code: int | None = None
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    finally:
        # Reap our direct child even if killing the group failed.
        # Do NOT return inside `finally`, which would swallow killpg errors.
        try:
            code = process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            code = process.wait(timeout=5)
    return code


def _drain_ready_now(selector, collector: OutputCollector) -> None:
    """Unconditionally drain bytes already buffered in the pipe without waiting on deadlines."""
    for _ in range(64):
        if not selector.get_map():
            break
        before = collector.total
        _read_ready(selector, collector, 0)
        if collector.total == before:
            break


def run(argv: Sequence[str], *, cwd: Path | str, env: Mapping[str, str], timeout: float,
        should_stop: Callable[[], bool] = lambda: False, max_chars: int = 32000,
        poll: float = 0.05, on_output: Callable[[str], None] | None = None) -> ProcessOutcome:
    """Start argv without shell interpolation and collect bounded UTF-8 output."""
    if os.name != "posix":
        raise JobProcessError("unavailable", "当前平台不支持 POSIX 命令执行。")
    if isinstance(argv, (str, bytes)) or not argv or any(not isinstance(arg, str) or "\0" in arg for arg in argv):
        raise JobProcessError("command", "命令参数无效。")
    started = time.monotonic()
    if should_stop():
        return ProcessOutcome("cancelled", None, "", 0, 0, 0.0)
    collector = OutputCollector(max_chars)
    reason = "exit"
    exit_code = None
    deadline = started + max(0.0, timeout)
    next_preview = started
    previewed_bytes = 0
    last_preview = ""
    try:
        with selectors.DefaultSelector() as selector:
            process = subprocess.Popen(list(argv), cwd=cwd, env=dict(env), stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       start_new_session=True, close_fds=True, bufsize=0)
            try:
                os.set_blocking(process.stdout.fileno(), False)
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    exited, polled_code = _has_exited_without_reap(process)
                    if exited:
                        exit_code = polled_code
                        break
                    if should_stop():
                        reason = "cancelled"
                        break
                    now = time.monotonic()
                    if now >= deadline:
                        reason = "timeout"
                        break
                    wait = min(poll, deadline - now)
                    if selector.get_map():
                        _read_ready(selector, collector, wait)
                    else:
                        time.sleep(wait)
                    if on_output is not None and now >= next_preview and collector.total != previewed_bytes:
                        next_preview = now + 0.2
                        previewed_bytes = collector.total
                        raw = collector.preview_bytes()
                        if raw is None:
                            on_output = None
                            continue
                        last_line = raw.rfind(b"\n")
                        if last_line < 0:
                            continue
                        preview = decode_output(raw[:last_line + 1], 65001)
                        if preview != last_preview:
                            last_preview = preview
                            try:
                                on_output(preview)
                            except Exception:  # Delivery must not change process lifetime.
                                on_output = None
            finally:
                try:
                    reaped_code = _terminate_group(process)
                    if reason == "exit" and exit_code is None:
                        exit_code = reaped_code
                    # Always drain bytes already sitting in the pipe before enforcing the
                    # leftover-writer deadline, so fast-exiting commands never drop output.
                    _drain_ready_now(selector, collector)
                    drain_deadline = time.monotonic() + 0.25
                    while selector.get_map() and time.monotonic() < drain_deadline:
                        _read_ready(selector, collector, 0.01)
                finally:
                    process.stdout.close()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise JobProcessError("process", f"命令进程启动或清理失败：{exc}") from exc
    output, omitted = collector.text(65001)
    return ProcessOutcome(reason, exit_code if reason == "exit" else None, output, collector.total,
                          omitted, round(time.monotonic() - started, 3))

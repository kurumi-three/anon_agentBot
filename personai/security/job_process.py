"""Run a command as the current user, owned by a Job Object (Windows).

This is not a sandbox. The process has the current user's full file and network
rights; that is what decision 0009's owner shell asks for. What this module
does guarantee is the lifecycle:

- The process is created suspended, put into a Job Object, then resumed, so
  nothing it starts can escape the Job before it is in place.
- Standard input is closed: a command waiting for input sees end of file.
- stdout and stderr share one pipe, read continuously while the process runs,
  so a chatty command never blocks on a full pipe. Only the head and tail of the
  output are kept, within one character budget.
- Timeout, cancellation and normal exit all end the whole Job, so no child or
  grandchild outlives the call.
- The environment block is exactly what the caller passes; nothing is
  inherited implicitly.

Programs a command hands to another process (for example a file opened through
its associated application by Explorer) are not children and are not in the
Job.
"""
from __future__ import annotations

import codecs
import ctypes
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional

# CreateProcessW accepts at most 32767 UTF-16 code units including the
# terminating null.
MAX_COMMAND_LINE_UNITS = 32766

_JOB_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


class JobProcessError(RuntimeError):
    """The command could not be started. ``stage`` names the step that failed;
    nothing was left running."""

    def __init__(self, stage: str, message: str, *, winerror: Optional[int] = None) -> None:
        self.stage = stage
        self.winerror = winerror
        super().__init__(message + (f"（错误码 {winerror}）" if winerror is not None else ""))


@dataclass(frozen=True)
class ProcessOutcome:
    # "exit": the process ended by itself; "timeout" or "cancelled": the Job was ended.
    reason: str
    exit_code: Optional[int]
    output: str
    total_bytes: int
    omitted_bytes: int
    seconds: float


def command_line_units(command_line: str) -> int:
    """Length in UTF-16 code units, the unit CreateProcessW's limit counts."""
    return len(command_line.encode("utf-16-le")) // 2


def oem_codepage() -> int:
    """The console code page programs write to a pipe with on this machine
    (936 on Simplified Chinese Windows, 437 on US English, and so on)."""
    if os.name != "nt":
        return 65001
    return int(ctypes.windll.kernel32.GetOEMCP())


def decode_output(data: bytes, codepage: Optional[int] = None) -> str:
    """Decode a command's output.

    An explicit ``codepage`` is used as given. Without one, UTF-8 is tried
    first and this machine's OEM code page is the fallback, because one pipe
    carries two kinds of writer:

    - PowerShell itself writes with the console code page (the OEM one).
    - The tools a command runs often write UTF-8 regardless: python under
      ``PYTHONIOENCODING=utf-8`` (which the sandbox sets), node, rg.

    Chinese GBK text is not valid UTF-8 in practice, so the two do not
    collide; ASCII decodes the same either way.
    """
    if codepage is None:
        utf8 = _utf8_text(data)
        if utf8 is not None:
            return utf8
        codepage = oem_codepage()
    try:
        return data.decode(f"cp{codepage}", errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def _utf8_text(data: bytes) -> Optional[str]:
    """``data`` as UTF-8, or None when it is not UTF-8 at all.

    The collector keeps the head and the tail of a stream and cuts between
    them at a byte offset, so an incomplete character can sit at either end.
    Those edge bytes are replaced instead of failing the whole buffer, which
    would otherwise push UTF-8 output into the GBK fallback.
    """
    start = 0
    while start < 3 and start < len(data) and 0x80 <= data[start] <= 0xBF:
        start += 1
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        text = decoder.decode(data[start:], final=False)
    except UnicodeDecodeError:
        return None
    pending = decoder.getstate()[0]
    if pending:
        text += pending.decode("utf-8", errors="replace")
    return text


def environment_from(names: Iterable[str], source: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """Only the named variables, matched case-insensitively as Windows does."""
    env = os.environ if source is None else source
    by_upper = {key.upper(): key for key in env}
    out = {}
    for name in names:
        key = by_upper.get(str(name).upper())
        if key is not None and env[key] != "":
            out[key] = env[key]
    return out


class _Collector:
    """Keeps the first and last bytes of a stream and counts everything.

    Each end keeps ``max_chars // 2`` characters' worth of bytes at up to 4
    bytes a character, so decoding never runs short of the budget. The text is
    trimmed to characters only at the end, after decoding.
    """

    def __init__(self, max_chars: int) -> None:
        self.half_chars = max(1, max_chars // 2)
        self._keep = self.half_chars * 4
        self._head = bytearray()
        self._tail: deque[bytes] = deque()
        self._tail_size = 0
        self.total = 0

    def add(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self._keep - len(self._head)
        if room > 0:
            self._head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self._tail.append(chunk)
            self._tail_size += len(chunk)
            while self._tail and self._tail_size - len(self._tail[0]) >= self._keep:
                self._tail_size -= len(self._tail.popleft())

    def preview_bytes(self) -> bytes | None:
        if self.total != len(self._head) + self._tail_size:
            return None
        return bytes(self._head) + b"".join(self._tail)

    def text(self, codepage: Optional[int]) -> tuple[str, int]:
        """The output, and how many bytes were left out of the middle."""
        tail_bytes = b"".join(self._tail)
        dropped = self.total - len(self._head) - len(tail_bytes)
        whole = decode_output(bytes(self._head) + tail_bytes, codepage)
        if dropped == 0 and len(whole) <= self.half_chars * 2:
            return whole, 0
        if dropped == 0:
            # Everything is in memory: trim the decoded text by characters.
            head, tail = whole[: self.half_chars], whole[-self.half_chars:]
            omitted, unit = len(whole) - len(head) - len(tail), "字"
        else:
            # The middle bytes were never kept: report how many were dropped.
            head = decode_output(bytes(self._head), codepage)[: self.half_chars]
            tail = decode_output(tail_bytes, codepage)[-self.half_chars:]
            omitted, unit = dropped, "字节"
        return f"{head}\n…（中间省略约 {omitted} {unit}）…\n{tail}", omitted


def run(command_line: str, *, cwd: Path | str, env: Mapping[str, str], timeout: float,
        should_stop: Callable[[], bool] = lambda: False, max_chars: int = 32000,
        codepage: Optional[int] = None, poll: float = 0.05,
        on_output: Optional[Callable[[str], None]] = None) -> ProcessOutcome:
    """Run ``command_line`` (passed to CreateProcessW unchanged) and wait."""
    if os.name != "nt":
        raise JobProcessError("unavailable", "当前平台不支持该命令执行方式。")
    if command_line_units(command_line) > MAX_COMMAND_LINE_UNITS:
        raise JobProcessError("command", "命令行超过 Windows 的长度上限，没有执行。")
    from personai.security import sandbox_windows as sw

    b = sw._win()
    page = codepage
    sa = sw._SA(ctypes.sizeof(sw._SA), None, True)
    in_rd, in_wr = ctypes.c_void_p(), ctypes.c_void_p()
    out_rd, out_wr = ctypes.c_void_p(), ctypes.c_void_p()
    for rd, wr in ((in_rd, in_wr), (out_rd, out_wr)):
        if not b.CreatePipe(ctypes.byref(rd), ctypes.byref(wr), ctypes.addressof(sa), 0):
            err = sw._last_error()
            _close(b, in_rd, in_wr, out_rd, out_wr)
            raise JobProcessError("pipe", "无法创建管道。", winerror=err)
    # The host keeps the stdin write end and the output read end; the child must
    # not inherit them.
    for handle in (in_wr, out_rd):
        b.SetHandleInformation(handle.value, sw._HANDLE_FLAG_INHERIT, 0)

    # Inherit exactly the child's two pipe ends, nothing else of this process.
    size = ctypes.c_size_t(0)
    b.InitAttrList(None, 1, 0, ctypes.byref(size))
    attrs = ctypes.create_string_buffer(size.value)
    handles = (ctypes.c_void_p * 2)(in_rd.value, out_wr.value)
    if not (b.InitAttrList(ctypes.addressof(attrs), 1, 0, ctypes.byref(size))
            and b.UpdateAttr(ctypes.addressof(attrs), 0, sw._PROC_HANDLE_LIST,
                             ctypes.addressof(handles), ctypes.sizeof(handles), None, None)):
        err = sw._last_error()
        _close(b, in_rd, in_wr, out_rd, out_wr)
        raise JobProcessError("attr", "无法配置进程属性。", winerror=err)

    si = sw._STARTUPINFOEXW()
    si.cb = ctypes.sizeof(si)
    si.dwFlags = sw._STARTF_USESTDHANDLES
    si.hStdInput, si.hStdOutput, si.hStdError = in_rd.value, out_wr.value, out_wr.value
    si.lpAttributeList = ctypes.addressof(attrs)
    pi = sw._PROCESS_INFORMATION()
    cmd_buf = ctypes.create_unicode_buffer(command_line)
    env_buf = sw._env_buffer(dict(env))
    flags = (sw._EXTENDED_STARTUPINFO_PRESENT | sw._CREATE_SUSPENDED | sw._CREATE_NO_WINDOW
             | sw._CREATE_UNICODE_ENVIRONMENT)
    started = time.monotonic()
    created = b.CreateProcessW(None, cmd_buf, None, None, True, flags,
                               ctypes.addressof(env_buf), str(cwd), ctypes.addressof(si), ctypes.byref(pi))
    err = sw._last_error()
    b.DeleteAttrList(ctypes.addressof(attrs))
    # The child's ends belong to it now. Closing our stdin write end gives the
    # child end of file on stdin.
    _close(b, in_rd, out_wr, in_wr)
    if not created:
        _close(b, out_rd)
        raise JobProcessError("create", "无法启动命令。", winerror=err)

    job = b.CreateJobObjectW(None, None)
    info = sw._EXT_LIMIT()
    info.BasicLimitInformation.LimitFlags = _JOB_LIMIT_KILL_ON_JOB_CLOSE
    if not (job and b.SetInfoJob(job, sw._JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
                                 ctypes.addressof(info), ctypes.sizeof(info))
            and b.AssignJob(job, pi.hProcess)):
        err = sw._last_error()
        b.TerminateProcess(pi.hProcess, 1)
        b.CloseHandle(pi.hThread)
        b.CloseHandle(pi.hProcess)
        if job:
            b.CloseHandle(job)
        _close(b, out_rd)
        raise JobProcessError("job", "无法把命令放进 Job，没有执行。", winerror=err)
    if b.ResumeThread(pi.hThread) == 0xFFFFFFFF:
        err = sw._last_error()
        b.TerminateJob(job, 1)
        b.CloseHandle(pi.hThread)
        b.CloseHandle(pi.hProcess)
        b.CloseHandle(job)
        _close(b, out_rd)
        raise JobProcessError("resume", "无法开始执行命令。", winerror=err)
    b.CloseHandle(pi.hThread)

    import msvcrt  # local: Windows-only

    collector = _Collector(max_chars)
    output_lock = threading.Lock()
    reader_fd = msvcrt.open_osfhandle(out_rd.value, os.O_RDONLY)

    def read() -> None:
        try:
            while True:
                chunk = os.read(reader_fd, 65536)
                if not chunk:
                    return
                with output_lock:
                    collector.add(chunk)
        except OSError:
            return
        finally:
            try:
                os.close(reader_fd)
            except OSError:
                pass
    reader = threading.Thread(target=read, name="job-process-output", daemon=True)
    reader.start()

    reason = "exit"
    deadline = started + max(0.0, timeout)
    next_preview = started
    last_preview = ""
    previewed_bytes = 0
    try:
        while b.WaitForSingle(pi.hProcess, int(poll * 1000)) == sw._WAIT_TIMEOUT:
            if should_stop():
                reason = "cancelled"
                break
            now = time.monotonic()
            if now >= deadline:
                reason = "timeout"
                break
            if on_output is not None and now >= next_preview:
                next_preview = now + 0.2
                with output_lock:
                    if collector.total == previewed_bytes:
                        continue
                    previewed_bytes = collector.total
                    # Keep the last preview once the collector drops middle bytes.
                    raw = collector.preview_bytes()
                if raw is None:
                    on_output = None
                    continue
                last_line = raw.rfind(b"\n")
                if last_line < 0:
                    continue
                preview = decode_output(raw[:last_line + 1], page)
                if preview != last_preview:
                    last_preview = preview
                    try:
                        on_output(preview)
                    except Exception:  # Preview delivery must not alter process lifetime.
                        on_output = None
    finally:
        # Read the exit code first: the process has already ended on its own,
        # so ending the Job below cannot change it.
        exit_code = None
        if reason == "exit":
            code = ctypes.c_ulong()
            if b.GetExitCode(pi.hProcess, ctypes.byref(code)):
                exit_code = int(code.value)
        # Every way out ends the whole Job: leftover children and grandchildren
        # die with it, which also closes their copies of the output pipe.
        # TerminateJob returns before they have all exited; wait until the Job
        # is empty, so nothing of the command is running when run() returns.
        b.TerminateJob(job, 1)
        b.WaitForSingle(pi.hProcess, 5000)
        _wait_until_empty(b, job, 5.0)
        b.CloseHandle(pi.hProcess)
        b.CloseHandle(job)
        reader.join(5)
    with output_lock:
        output, omitted = collector.text(page)
        total_bytes = collector.total
    return ProcessOutcome(reason=reason, exit_code=exit_code, output=output, total_bytes=total_bytes,
                          omitted_bytes=omitted, seconds=round(time.monotonic() - started, 3))


class _JobAccounting(ctypes.Structure):
    _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong), ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaultCount", ctypes.c_ulong), ("TotalProcesses", ctypes.c_ulong),
                ("ActiveProcesses", ctypes.c_ulong), ("TotalTerminatedProcesses", ctypes.c_ulong)]


_JOBOBJECT_BASIC_ACCOUNTING_INFORMATION = 1


def _active_processes(b, job) -> int | None:
    info = _JobAccounting()
    if not b.QueryInfoJob(job, _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION, ctypes.addressof(info),
                          ctypes.sizeof(info), None):
        return None
    return int(info.ActiveProcesses)


def _wait_until_empty(b, job, limit: float) -> bool:
    deadline = time.monotonic() + limit
    while True:
        active = _active_processes(b, job)
        if active == 0:
            return True
        if active is None or time.monotonic() >= deadline:
            return False
        time.sleep(0.01)


def terminate_job_and_wait(job: int, *, timeout: float = 5.0) -> bool:
    """Stop the whole Windows Job and confirm it has no active processes."""
    from personai.security.sandbox_windows import _win

    b = _win()
    return bool(b.TerminateJob(job, 1)) and _wait_until_empty(b, job, timeout)


def _close(b, *handles: ctypes.c_void_p) -> None:
    for handle in handles:
        if handle and handle.value:
            b.CloseHandle(handle.value)
            handle.value = None

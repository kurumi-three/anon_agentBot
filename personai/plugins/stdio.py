"""Small MCP tools-only stdio client. No sampling, roots, resources or HTTP.

One process per discovery/call. Blocking pipe IO lives in a bounded worker;
the caller enforces deadlines/cancellation and always reaps the process.
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from personai.common.log import get_logger

from .package import PluginError, is_reserved_env_name

_log = get_logger("plugins.stdio")

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = frozenset({"2024-11-05", "2025-03-26", "2025-06-18"})
MAX_MESSAGE_BYTES = 256_000


class _WindowsJob:
    """Kill the child and its ordinary descendants when the host closes/dies."""
    def __init__(self, process):
        from ctypes import wintypes as w
        class Basic(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                        ("flags", w.DWORD), ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t),
                        ("active_limit", w.DWORD), ("affinity", ctypes.c_size_t),
                        ("priority", w.DWORD), ("scheduling", w.DWORD)]
        class IO(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in ("ro", "wo", "oo", "rb", "wb", "ob")]
        class Limits(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", IO), ("process_mem", ctypes.c_size_t),
                        ("job_mem", ctypes.c_size_t), ("peak_process", ctypes.c_size_t),
                        ("peak_job", ctypes.c_size_t)]
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
        kernel.CreateJobObjectW.restype = w.HANDLE
        kernel.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        kernel.SetInformationJobObject.restype = w.BOOL
        kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        kernel.AssignProcessToJobObject.restype = w.BOOL
        kernel.CloseHandle.argtypes = [w.HANDLE]
        kernel.CloseHandle.restype = w.BOOL
        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise PluginError("无法建立插件进程退出保护。")
        limits = Limits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (not kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
                or not kernel.AssignProcessToJobObject(self.handle, int(process._handle))):
            self.close()
            raise PluginError("无法隔离插件进程生命周期，已拒绝启动。")

    def close(self, *, wait: bool = False):
        if not self.handle:
            return
        try:
            if wait:
                # Waiting for Popen alone can leave the Python launcher child
                # holding package or working-directory handles on Windows.
                from personai.security.job_process import terminate_job_and_wait

                if not terminate_job_and_wait(self.handle):
                    _log.warning("等待插件进程树退出未完成。")
        finally:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def child_environment(data_dir: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    # Do not inherit API keys, PERSONAI_DATA_DIR, PYTHONPATH or the whole config.
    names = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL", "PATH", "PATHEXT",
             "SYSTEMDRIVE", "COMSPEC", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
             "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "HOMEDRIVE", "HOMEPATH",
             "HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
             "UV_CACHE_DIR", "UV_TOOL_DIR", "UV_INDEX_URL",
             "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
             "http_proxy", "https_proxy", "all_proxy", "no_proxy")
    env = {key: os.environ[key] for key in names if key in os.environ}
    env.update({"PYTHONIOENCODING": "utf-8", "PERSONAI_PLUGIN_DATA_DIR": str(data_dir)})
    if extra:
        # 插件声明的环境变量（command-stdio 固定 env 或 configSchema 绑定 env）。
        # 只允许注入非保留键，禁止覆写 PATH / PYTHON* / PERSONAI_* 等宿主变量。
        for key, value in extra.items():
            if is_reserved_env_name(key):
                raise PluginError(f"拒绝覆盖系统保留环境变量：{key}。")
            env[key] = value
    return env


class MCPProcess:
    def __init__(self):
        self._cancelled = threading.Event()
        self._lock = threading.RLock()
        self._process = None
        self._job = None
        self._sandbox_handle = None
        self._sandbox_session = None

    def cancel(self):
        self._cancelled.set()
        self._terminate()

    def _terminate(self):
        with self._lock:
            handle, session = self._sandbox_handle, self._sandbox_session
            if handle is not None:
                try:
                    handle.terminate()
                except OSError:
                    pass
                self._sandbox_handle = None
            if session is not None:
                try:
                    session.close()
                except Exception:  # noqa: BLE001 — best-effort revoke+delete on cancel
                    pass
                self._sandbox_session = None
            process = self._process
            if self._job:
                self._job.close(wait=True)
                self._job = None
            if process:
                if os.name != "nt":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif process.poll() is None:
                    try:
                        process.kill()
                    except OSError:
                        pass
                # kill() 只发终止信号，不等句柄释放；Windows 上测试进程
                # 随后 rmtree 数据目录会撞 WinError 32（子进程 cwd 在其中）。
                try:
                    process.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    pass

    def run(self, python: str, entry: Path, data_dir: Path, action: Callable,
            *, timeout: float, should_stop: Callable[[], bool] = lambda: False,
            command: list[str] | None = None, command_env: dict[str, str] | None = None):
        """启动一个 MCP stdio 子进程并执行 action(rpc)。

        两种启动方式：
        - python 入口（python + entry）：包内脚本，隔离解释器参数。
        - command 启动（command=[argv...]）：外部命令型 MCP（npx/uvx 等），
          command_env 是清单声明的固定环境变量。此时 python/entry 被忽略。
        """
        if self._cancelled.is_set() or should_stop():
            raise PluginError("插件操作已取消，未启动。")
        deadline = time.monotonic() + timeout
        output = queue.Queue(maxsize=1)
        process = None
        worker = None
        argv = command if command else [python, "-I", "-B", "-u", "-X", "utf8", str(entry)]
        try:
            with self._lock:
                if self._cancelled.is_set() or should_stop():
                    raise PluginError("插件操作已取消，未启动。")
                from personai.security.execution import prepare_process
                try:
                    launch = prepare_process(argv, data_dir)
                except (ValueError, PermissionError) as exc:
                    raise PluginError(str(exc)) from exc
                process = subprocess.Popen(
                    launch.argv,
                    cwd=str(launch.cwd),
                    env=child_environment(data_dir, command_env),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    shell=False, close_fds=True,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    start_new_session=os.name != "nt",
                )
                self._process = process
                if os.name == "nt":
                    self._job = _WindowsJob(process)

            def io_work():
                try:
                    rpc = _RPC(process)
                    initialized = rpc.request("initialize", {
                        "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                        "clientInfo": {"name": "PersonAI", "version": "0.3.0"},
                    })
                    if initialized.get("protocolVersion") not in SUPPORTED_PROTOCOL_VERSIONS:
                        raise PluginError("插件不支持兼容的 MCP 工具协议版本。")
                    if not isinstance(initialized.get("capabilities", {}).get("tools"), dict):
                        raise PluginError("插件没有声明 MCP tools 能力。")
                    rpc.notify("notifications/initialized")
                    output.put((True, action(rpc)))
                except Exception as exc:
                    output.put((False, exc))

            worker = threading.Thread(target=io_work, name="plugin-stdio", daemon=True)
            worker.start()
            while True:
                if self._cancelled.is_set() or should_stop():
                    raise PluginError("插件操作已取消；已发生的操作不会自动撤销。")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PluginError("插件响应超时，进程已停止；不会自动重试。")
                try:
                    ok, result = output.get(timeout=min(0.05, remaining))
                except queue.Empty:
                    continue
                if self._cancelled.is_set() or should_stop():
                    raise PluginError("插件操作已取消，忽略迟到的响应。")
                if not ok:
                    if isinstance(result, PluginError):
                        raise result
                    raise PluginError(f"插件通信失败（{type(result).__name__}）。")
                return result
        except OSError as exc:
            if command:
                raise PluginError(f"无法启动插件命令（{type(exc).__name__}）。请确认命令已安装并在 PATH 中。") from exc
            raise PluginError(f"无法启动插件 Python（{type(exc).__name__}）。") from exc
        finally:
            self._terminate()
            if process:
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            if worker:
                worker.join(timeout=1)
            if process:
                for pipe in (process.stdin, process.stdout):
                    if pipe:
                        pipe.close()
            with self._lock:
                self._process = None

    def run_sandboxed(self, runtime: Path, entry: Path, action: Callable, *, timeout: float,
                      should_stop: Callable[[], bool] = lambda: False,
                      read_paths: tuple[Path, ...] = (), write_paths: tuple[Path, ...] = (),
                      session_name: str | None = None):
        """Run a python-stdio plugin inside the OS sandbox and execute action(rpc).

        ``runtime`` is the host-configured restricted interpreter; its directory
        is made readable through the backend's shared runtime grant, never edited
        per launch. ``entry`` is the verified package script. The plugin reads
        only the runtime, entry's package and the per-call input copies in
        read_paths, and writes only write_paths (the per-call output dir). No plugin
        data dir is passed and the host environment is not inherited. If no sandbox
        backend is available, this refuses — it never falls back to a bare Popen.
        """
        from personai.security.execution import ProcessSpec, process_sandbox
        from personai.security.sandbox_windows import SandboxError

        if self._cancelled.is_set() or should_stop():
            raise PluginError("插件操作已取消，未启动。")
        sandbox = process_sandbox()
        if not sandbox.available():
            notes = "；".join(sandbox.guarantee().notes) or "当前平台不支持受限插件执行。"
            raise PluginError(f"无法在受限环境中启动插件：{notes}")

        deadline = time.monotonic() + timeout
        output: queue.Queue = queue.Queue(maxsize=1)
        worker = None
        # One profile per launch: concurrent plugins must never share a profile,
        # or one call's cleanup would revoke another call's grants.
        name = session_name or f"PersonAI.Plugin.{uuid.uuid4().hex[:16]}"
        # The restricted process's working directory must be a directory the
        # container can access, never the plugin data dir. Prefer the per-call
        # writable output dir; otherwise the runtime's own directory (readable
        # through allow_runtime below). runtime is python.exe, so use its parent.
        runtime_dir = runtime.parent
        cwd = write_paths[0] if write_paths else runtime_dir
        command_line = _python_command_line(runtime, entry)
        try:
            with self._lock:
                if self._cancelled.is_set() or should_stop():
                    raise PluginError("插件操作已取消，未启动。")
                session = sandbox.open_session(name)
                self._sandbox_session = session
                try:
                    session.allow_runtime(runtime_dir)
                    for path in (entry.parent, *read_paths):
                        session.allow_read(path)
                    for path in write_paths:
                        session.allow_write(path)
                    handle = session.launch(ProcessSpec(command_line=command_line, cwd=Path(cwd)))
                except Exception:
                    try:
                        session.close()
                    except Exception as cleanup:  # noqa: BLE001 — keep the launch error
                        _log.warning("受限插件启动失败后清理未完成：%s", cleanup)
                    self._sandbox_session = None
                    raise
                self._sandbox_handle = handle

            def io_work():
                try:
                    rpc = _RPC(_SandboxPipes(handle))
                    initialized = rpc.request("initialize", {
                        "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                        "clientInfo": {"name": "PersonAI", "version": "0.3.0"},
                    })
                    if initialized.get("protocolVersion") not in SUPPORTED_PROTOCOL_VERSIONS:
                        raise PluginError("插件不支持兼容的 MCP 工具协议版本。")
                    if not isinstance(initialized.get("capabilities", {}).get("tools"), dict):
                        raise PluginError("插件没有声明 MCP tools 能力。")
                    rpc.notify("notifications/initialized")
                    output.put((True, action(rpc)))
                except Exception as exc:  # noqa: BLE001 — surfaced through the queue
                    output.put((False, exc))

            worker = threading.Thread(target=io_work, name="plugin-stdio-sandboxed", daemon=True)
            worker.start()
            while True:
                if self._cancelled.is_set() or should_stop():
                    raise PluginError("插件操作已取消；已发生的操作不会自动撤销。")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PluginError("插件响应超时，进程已停止；不会自动重试。")
                try:
                    ok, result = output.get(timeout=min(0.05, remaining))
                except queue.Empty:
                    continue
                if self._cancelled.is_set() or should_stop():
                    raise PluginError("插件操作已取消，忽略迟到的响应。")
                if not ok:
                    if isinstance(result, PluginError):
                        raise result
                    raise PluginError(f"插件通信失败（{type(result).__name__}）。")
                return result
        except PluginError:
            raise
        except SandboxError as exc:
            raise PluginError(f"无法在受限环境中启动插件：{exc}") from exc
        except OSError as exc:
            raise PluginError(f"无法启动受限插件（{type(exc).__name__}）。") from exc
        finally:
            self._terminate()
            if worker:
                worker.join(timeout=1)


class PersistentMCPSession:
    """Reusable stdio MCP session for plugins that opt into ``keepAlive``.

    Keeps a single initialized subprocess alive across tool calls to avoid
    repeated cold-start latency and support stateful MCP servers. Any timeout,
    cancellation, or transport error immediately terminates the process so a
    desynchronized stream is never reused.
    """

    def __init__(
        self,
        *,
        python: str,
        entry: Path | None,
        data_dir: Path,
        command: list[str] | None = None,
        command_env: dict[str, str] | None = None,
        redact_values: tuple[str, ...] = (),
    ):
        self._python = python
        self._entry = entry
        self._data_dir = data_dir
        self._command = list(command) if command else None
        self._command_env = dict(command_env) if command_env else None
        self.redact_values = redact_values
        self._lock = threading.RLock()
        self._cancelled = threading.Event()
        self._process = None
        self._job = None
        self._rpc: _RPC | None = None
        self.last_used = time.monotonic()

    def is_alive(self) -> bool:
        with self._lock:
            return (
                not self._cancelled.is_set()
                and self._process is not None
                and self._rpc is not None
                and self._process.poll() is None
            )

    def is_idle(self, ttl_seconds: float) -> bool:
        return (time.monotonic() - self.last_used) > ttl_seconds

    def cancel(self) -> None:
        self._cancelled.set()
        self.close()

    def close(self) -> None:
        with self._lock:
            process = self._process
            job = self._job
            self._process = None
            self._job = None
            self._rpc = None
        if job:
            job.close(wait=True)
        if process:
            if os.name != "nt":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            elif process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass
            try:
                process.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
            for pipe in (process.stdin, process.stdout):
                if pipe:
                    try:
                        pipe.close()
                    except OSError:
                        pass

    def _start_locked(self) -> _RPC:
        argv = (
            self._command
            if self._command
            else [self._python, "-I", "-B", "-u", "-X", "utf8", str(self._entry)]
        )
        from personai.security.execution import prepare_process

        try:
            launch = prepare_process(argv, self._data_dir)
        except (ValueError, PermissionError) as exc:
            raise PluginError(str(exc)) from exc
        try:
            process = subprocess.Popen(
                launch.argv,
                cwd=str(launch.cwd),
                env=child_environment(self._data_dir, self._command_env),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                shell=False,
                close_fds=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name != "nt",
            )
        except OSError as exc:
            if self._command:
                raise PluginError(f"无法启动插件命令（{type(exc).__name__}）。请确认命令已安装并在 PATH 中。") from exc
            raise PluginError(f"无法启动插件 Python（{type(exc).__name__}）。") from exc
        self._process = process
        if os.name == "nt":
            self._job = _WindowsJob(process)
        rpc = _RPC(process)
        self._rpc = rpc
        return rpc

    def run(
        self,
        action: Callable,
        *,
        timeout: float,
        should_stop: Callable[[], bool] = lambda: False,
    ):
        if self._cancelled.is_set() or should_stop():
            raise PluginError("插件操作已取消，未启动。")
        deadline = time.monotonic() + timeout
        output: queue.Queue = queue.Queue(maxsize=1)
        needs_handshake = False
        with self._lock:
            if self._cancelled.is_set() or should_stop():
                raise PluginError("插件操作已取消，未启动。")
            if self._process is None or self._rpc is None or self._process.poll() is not None:
                self.close()
                rpc = self._start_locked()
                needs_handshake = True
            else:
                rpc = self._rpc

        def io_work():
            try:
                if needs_handshake:
                    initialized = rpc.request("initialize", {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "PersonAI", "version": "0.3.0"},
                    })
                    if initialized.get("protocolVersion") not in SUPPORTED_PROTOCOL_VERSIONS:
                        raise PluginError("插件不支持兼容的 MCP 工具协议版本。")
                    if not isinstance(initialized.get("capabilities", {}).get("tools"), dict):
                        raise PluginError("插件没有声明 MCP tools 能力。")
                    rpc.notify("notifications/initialized")
                output.put((True, action(rpc)))
            except Exception as exc:  # noqa: BLE001
                output.put((False, exc))

        worker = threading.Thread(target=io_work, name="plugin-stdio-keepalive", daemon=True)
        worker.start()
        try:
            while True:
                if self._cancelled.is_set() or should_stop():
                    self.close()
                    raise PluginError("插件操作已取消；已发生的操作不会自动撤销。")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.close()
                    raise PluginError("插件响应超时，进程已停止；不会自动重试。")
                try:
                    ok, result = output.get(timeout=min(0.05, remaining))
                except queue.Empty:
                    continue
                if self._cancelled.is_set() or should_stop():
                    self.close()
                    raise PluginError("插件操作已取消，忽略迟到的响应。")
                if not ok:
                    self.close()
                    if isinstance(result, PluginError):
                        raise result
                    raise PluginError(f"插件通信失败（{type(result).__name__}）。")
                self.last_used = time.monotonic()
                return result
        finally:
            if not self.is_alive():
                worker.join(timeout=1)


def _python_command_line(runtime: Path, entry: Path) -> str:
    """Quoted command line for the restricted interpreter running the entry
    script, isolated and unbuffered, UTF-8. A single string because the Windows
    backend hands it to CreateProcessW verbatim."""
    parts = [str(runtime), "-I", "-B", "-u", "-X", "utf8", str(entry)]
    return " ".join(f'"{p}"' if (" " in p or not p) else p for p in parts)


class _SandboxPipes:
    """Adapts a SandboxedHandle to the .stdin / .stdout.readline interface _RPC
    expects, so the MCP client code is identical on both launch paths."""

    def __init__(self, handle):
        self.stdin = handle.stdin
        self.stdout = handle.stdout


class _RPC:
    def __init__(self, process):
        self.process = process
        self.counter = 0

    def send(self, value):
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
        if len(raw) > MAX_MESSAGE_BYTES:
            raise PluginError("插件请求超过大小限制。")
        self.process.stdin.write(raw)
        self.process.stdin.flush()

    def notify(self, method):
        self.send({"jsonrpc": "2.0", "method": method})

    def request(self, method, params):
        self.counter += 1
        request_id = self.counter
        self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        for _ in range(64):
            raw = self.process.stdout.readline(MAX_MESSAGE_BYTES + 1)
            if not raw:
                raise PluginError("插件提前退出或关闭了输出；请检查入口及所选 Python 中的依赖。")
            if len(raw) > MAX_MESSAGE_BYTES or not raw.endswith(b"\n"):
                raise PluginError("插件输出过大或不是逐行 JSON-RPC。")
            try:
                message = json.loads(raw)
            except (ValueError, UnicodeError) as exc:
                raise PluginError("插件 stdout 必须只包含 MCP JSON-RPC，日志应写入 stderr。") from exc
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise PluginError("无效的 MCP 消息。")
            if "method" in message:
                if "id" in message:
                    self.send({"jsonrpc": "2.0", "id": message["id"],
                               "error": {"code": -32601, "message": "Host requests are not supported"}})
                continue
            if message.get("id") != request_id:
                raise PluginError("MCP 响应 ID 不匹配。")
            if "error" in message:
                raise PluginError("插件返回 MCP 错误；未自动重试。")
            result = message.get("result")
            if not isinstance(result, dict):
                raise PluginError("无效的 MCP 结果。")
            return result
        raise PluginError("插件发送了过多的非响应消息。")

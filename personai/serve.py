"""Headless Web / Server entrypoint (`personai serve` / `python main.py web`).

Modeled on DeepSeek Harness (`dsh --profile web`): boots the full AgentHost,
official/community plugins (such as `builtin.qq` / OneBot adapters), local
embeddings, headless task coordinator, and the authenticated FastAPI + WebSocket
Unified Workbench (`/app/`) with zero `PySide6` or desktop display dependencies.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import os
from pathlib import Path
import signal
import socket
import sys
import threading
from urllib.parse import quote
import webbrowser

from personai.admin.workbench import HeadlessTaskCoordinator, set_workbench_coordinator
from personai.backups.restore import apply_pending_restore
from personai.common.build_info import build_fingerprint
from personai.common.lifecycle import ApplicationLifecycle
from personai.common.log import get_logger
from personai.config import ensure_personai_dir, load_app_config
from personai.services.agent_api_service import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    AgentApiService,
    AgentApiSettings,
    load_or_create_api_token,
)

_log = get_logger("serve")


class _ProcessFileLock:
    """Cross-platform OS file lock on `.personai/instance.web.lock` without PySide6."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._fh = None

    def acquire(self) -> bool:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self._path, "a+b")  # noqa: SIM115
        try:
            fh.seek(0)
            if os.name == "nt":
                import msvcrt

                fh.write(b"0")
                fh.flush()
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fh.seek(0)
            fh.truncate()
            fh.write(f"{os.getpid()}\n".encode("ascii"))
            fh.flush()
            self._fh = fh
            return True
        except OSError:
            fh.close()
            return False

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass


def _is_ssh_or_headless() -> bool:
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY") or os.environ.get("SSH_CLIENT"):
        return True
    if sys.platform.startswith("linux") and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return True
    return False


def _lan_ipv4() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return ""


def build_workbench_urls(host: str, port: int, token: str) -> list[str]:
    encoded = quote(token, safe="")
    suffix = f":{int(port)}/app/#token={encoded}"
    normalized = str(host or DEFAULT_HOST).strip()
    if normalized in {"0.0.0.0", "::"}:
        urls = [f"http://127.0.0.1{suffix}"]
        lan = _lan_ipv4()
        if lan:
            urls.append(f"http://{lan}{suffix}")
        return urls
    if ":" in normalized and not normalized.startswith("["):
        normalized = f"[{normalized}]"
    return [f"http://{normalized}{suffix}"]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="personai serve",
        description="启动无桌面依赖的 PersonAI Web 工作台与插件后台（对标 dsh --profile web）。",
    )
    parser.add_argument("--host", default="", help="监听地址（默认读取配置或 127.0.0.1；填 0.0.0.0 可供局域网/反代访问）")
    parser.add_argument("--port", type=int, default=0, help=f"监听端口（默认读取配置或 {DEFAULT_PORT}）")
    parser.add_argument("--allow-lan", action="store_true", help="允许绑定非本机回环地址（如 0.0.0.0 或局域网 IP）")
    parser.add_argument("--no-open", action="store_true", help="启动后不自动打开本地默认浏览器（SSH/Linux 无桌面下自动生效）")
    return parser.parse_args(argv)


def _prune_sessions_once() -> None:
    try:
        from personai.agent import sessions as agent_sessions
        from personai.common.scratch import DEFAULT_SCRATCH_RETENTION_DAYS, prune_scratch_dirs

        cfg = load_app_config()
        days = int(cfg.get("agentSessionRetentionDays", 60) or 0)
        removed = agent_sessions.prune_old_sessions(keep_days=days)
        if removed:
            _log.info("会话保留策略：清理了 %d 场过期终态会话", removed)
        scratch_days = int(cfg.get("scratchRetentionDays", DEFAULT_SCRATCH_RETENTION_DAYS) or 0)
        pruned_files = prune_scratch_dirs(keep_days=scratch_days)
        if pruned_files:
            _log.info("临时草稿清理：移除了 %d 个过期 scratch 文件", pruned_files)
    except Exception as exc:  # noqa: BLE001
        _log.warning("会话清理跳过: %s", exc)


def run_headless(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    _log.info("PersonAI Headless Web 启动：%s", build_fingerprint())

    data_dir = ensure_personai_dir()
    lock = _ProcessFileLock(data_dir / "instance.web.lock")
    if not lock.acquire():
        _log.error("数据目录 %s 已有另一个无头服务实例在运行", data_dir)
        print("personai web: 已有无头实例正在运行，本次退出。", file=sys.stderr)
        return 1

    try:
        restored = apply_pending_restore()
        if restored.get("state") == "rolled_back":
            _log.warning("备份恢复已回滚：%s", restored.get("message"))
    except Exception:
        _log.exception("备份恢复未完成，停止启动以保护数据")
        lock.release()
        return 1

    from personai.agent.host import assemble_agent_host
    from personai.services.local_embedding_service import get_local_embedding_service
    from personai.services.plugin_host_service import get_application_plugins

    application_plugins = get_application_plugins()
    host = assemble_agent_host(
        application_plugins.model_service,
        tool_hooks=application_plugins.host.tool_hooks,
    )
    try:
        recovery = host.recover(stale_session_status="interrupted", local_only=True)
        _log.info(
            "会话启动恢复：标记中断 %d 场，保留待核实 %d 场",
            len(recovery["recovered"]),
            len(recovery["skippedSessionIds"]),
        )
    except Exception:
        _log.exception("会话启动恢复失败，停止启动")
        lock.release()
        return 1

    coordinator = HeadlessTaskCoordinator()
    set_workbench_coordinator(coordinator)
    from personai.services.scheduled_job_runner import HeadlessScheduler

    headless_scheduler = HeadlessScheduler(coordinator=coordinator)

    base = AgentApiSettings.load()
    bind_host = str(args.host or base.host or DEFAULT_HOST).strip()
    bind_port = int(args.port or base.port or DEFAULT_PORT)
    allow_lan = bool(
        args.allow_lan
        or base.allow_lan
        or bind_host not in {"127.0.0.1", "localhost", "::1", "[::1]"}
    )
    token = base.api_token or load_or_create_api_token()
    settings = replace(
        base,
        enabled=True,
        host=bind_host,
        port=bind_port,
        api_token=token,
        allow_lan=allow_lan,
    )
    api_service = AgentApiService(settings=settings, startup_timeout=10.0)
    local_embeddings = get_local_embedding_service()

    lifecycle = ApplicationLifecycle()
    lifecycle.add("启动任务接续", host.startup_continuation.stop)
    lifecycle.add("定时委托心跳", headless_scheduler.stop)
    lifecycle.add("Agent API", api_service.stop)
    lifecycle.add("插件入站", application_plugins.stop_ingress)
    lifecycle.add("命令作业", host.command_jobs.shutdown)
    lifecycle.add("任务运行时", coordinator.shutdown)
    lifecycle.add("内置服务插件", application_plugins.shutdown)
    lifecycle.add("本地向量服务", local_embeddings.stop)
    from personai.common.event_bus import get_event_bus
    from personai.plugins.manager import get_plugin_manager, shutdown_plugins

    lifecycle.add("插件进程", shutdown_plugins)
    lifecycle.add("实例锁", lock.release)

    if not api_service.start() or not api_service.wait_until_ready(12.0):
        status = api_service.status()
        print(
            f"personai web: 启动失败（{bind_host}:{bind_port}）— {status.get('error') or '端口不可用'}",
            file=sys.stderr,
        )
        lifecycle.shutdown()
        return 1

    for name, start in (
        ("社区插件事件", lambda: get_plugin_manager().start_events(get_event_bus())),
        ("本地向量服务", local_embeddings.start_background),
        ("内置服务插件", application_plugins.start_background),
        ("定时委托心跳", headless_scheduler.start),
        ("启动任务接续", host.startup_continuation.start),
    ):
        try:
            start()
        except Exception as exc:  # noqa: BLE001
            _log.error("%s 启动跳过 (%s)", name, type(exc).__name__)

    threading.Thread(target=_prune_sessions_once, name="session-prune", daemon=True).start()

    urls = build_workbench_urls(bind_host, bind_port, token)
    for url in urls:
        print(f"personai web: {url}", flush=True)

    if not args.no_open and not _is_ssh_or_headless():
        try:
            webbrowser.open(urls[0])
        except Exception as exc:  # noqa: BLE001
            _log.warning("自动打开浏览器跳过 (%s)", type(exc).__name__)

    stop_event = threading.Event()

    def _request_stop(_signum: int, _frame: object) -> None:
        stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _request_stop)
            except ValueError:
                pass

    try:
        while not stop_event.is_set() and api_service.running:
            stop_event.wait(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        lifecycle.shutdown()
    return 0


def main() -> int:
    return run_headless(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())

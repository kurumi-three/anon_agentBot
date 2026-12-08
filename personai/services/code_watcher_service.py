"""同进程版 code_watcher。

不再 spawn 子进程 + 文件桥轮询。主进程直接持有 watchdog Observer，
用 QTimer 周期 drain 变更：仍写 code-context.json（兼容诊断页/其他读取方），
同时通过 on_changes 回调把变更实时推给调用方（驱动 AI 用，不必轮询文件）。

这是换 Python 独有的架构收益——Electron 版只能 spawn + JSON 文件桥。
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QTimer
from watchdog.observers import Observer

from personai.perception.code_watcher.config import get_code_watcher_config
from personai.perception.code_watcher.summary import write_snapshot
from personai.perception.code_watcher.watcher import ChangeRecord, CodeChangeHandler

from personai.workspace import workspaces
from personai.common.runtime_status import update_runtime_status

from personai.common.log import get_logger

_log = get_logger("code_watcher_service")


class CodeWatcherService:
    def __init__(
        self, on_changes: Optional[Callable[[list[ChangeRecord]], None]] = None
    ) -> None:
        self._on_changes = on_changes
        self._observer: Optional[Observer] = None
        self._handlers: list[CodeChangeHandler] = []
        self._timer: Optional[QTimer] = None
        self._config: dict = {}
        self._project_name: Optional[str] = None

    def _write_status(self, **values) -> None:
        try:
            update_runtime_status("code_watcher", values)
        except Exception as e:  # noqa: BLE001
            _log.warning(f"写运行状态失败: {e}")

    def _resolve_watch_dirs(self) -> list[str]:
        """优先监听**当前活跃项目**；没配项目时回退到 config.watch_dirs 或 cwd。

        这样桌宠默认能帮你真正在写的那个项目，而不是只盯着 personAi 自身。
        """
        active_dir = workspaces.active_watch_dir()
        if active_dir:
            active = workspaces.get_active()
            self._project_name = active["name"] if active else None
            return [active_dir]
        self._project_name = None
        return self._config.get("watch_dirs") or [str(Path.cwd())]

    def start(self) -> None:
        # 同一时刻只保留一个监听器:启动延迟期间 restart() 可能已先起了一份,
        # 再起一份时 stop() 只会停掉后者,前者的线程会一直监听。
        if self._observer is not None:
            return
        try:
            self._config = get_code_watcher_config()
        except Exception as e:  # noqa: BLE001
            self._write_status(enabled=False, running=False, lastError=str(e), watchedDirs=[])
            _log.warning(f"读取配置失败: {e}")
            return
        if not self._config.get("enabled", True):
            self._write_status(enabled=False, running=False, lastError=None, watchedDirs=[])
            return

        watch_dirs = self._resolve_watch_dirs()
        ignore = self._config.get("ignore_patterns", [])

        self._observer = Observer()
        self._observer.daemon = True  # 卡住时随进程一起收走，不阻塞退出
        valid_dirs: list[str] = []
        for d in watch_dirs:
            p = Path(d).resolve()
            if not p.is_dir():
                continue
            h = CodeChangeHandler(str(p), ignore)
            self._observer.schedule(h, str(p), recursive=True)
            self._handlers.append(h)
            valid_dirs.append(str(p))
        if not valid_dirs:
            self._observer = None
            self._write_status(
                enabled=True,
                running=False,
                lastError="没有可监听目录",
                watchedDirs=[],
                projectName=self._project_name,
            )
            return
        try:
            self._observer.start()
        except Exception as e:  # noqa: BLE001
            self._observer = None
            self._handlers.clear()
            self._write_status(
                enabled=True,
                running=False,
                lastError=str(e),
                watchedDirs=valid_dirs,
                projectName=self._project_name,
            )
            _log.warning(f"启动失败: {e}")
            return

        interval_ms = self._config.get("snapshot_interval_ms", 5000)
        self._timer = QTimer()
        self._timer.timeout.connect(self._tick)
        self._timer.start(interval_ms)
        self._write_status(
            enabled=True,
            running=True,
            lastError=None,
            watchedDirs=valid_dirs,
            projectName=self._project_name,
            snapshotIntervalMs=interval_ms,
        )

    def _tick(self) -> None:
        try:
            all_changes: list[ChangeRecord] = []
            for h in self._handlers:
                all_changes.extend(h.drain())
            if not all_changes:
                return
            write_snapshot(all_changes, self._config, project_name=self._project_name)
            self._write_status(lastError=None)
            if self._on_changes:
                self._on_changes(all_changes)
        except Exception as e:  # noqa: BLE001
            self._write_status(lastError=str(e))
            _log.warning(f"快照失败: {e}")

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if self._observer is not None:
            self._observer.stop()
            # 带超时 join：watchdog observer 偶尔卡在文件句柄上，
            # 无限 join 会让整个程序退不出去。超时后放手，daemon 线程随进程收走。
            self._observer.join(timeout=2.0)
            self._observer = None
        self._handlers.clear()
        self._write_status(running=False)

    def restart(self) -> None:
        """切换活跃项目后调用：停掉旧监听、按新活跃项目重新开始。"""
        self.stop()
        self.start()

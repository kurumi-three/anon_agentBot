"""环境感知：周期读前台窗口，做反作弊本地检测。

命中内核级反作弊游戏时（仅在「命中 ↔ 未命中」状态翻转时）通过 on_anti_cheat
通知主进程隐藏桌宠——封号防护，与隐私开关无关，命中信息不落盘、不发 AI。

Electron 版同样 10s 轮询、仅翻转时通知；这里逻辑同构，只是探测同进程完成。
"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QTimer

from personai.perception.active_window import available as aw_available, get_active_window
from personai.perception.anti_cheat import AntiCheatMatch, detect_anti_cheat

from personai.common.log import get_logger

_log = get_logger("env_awareness_service")

INTERVAL_MS = 10_000


class EnvAwarenessService:
    def __init__(
        self,
        on_anti_cheat: Optional[Callable[[bool, Optional[AntiCheatMatch]], None]] = None,
    ) -> None:
        self._on_anti_cheat = on_anti_cheat
        self._timer: Optional[QTimer] = None
        self._last_active = False

    def start(self) -> None:
        if not aw_available():
            _log.info("pywin32/psutil 未安装，活动窗口与反作弊感知已禁用")
            return
        self._timer = QTimer()
        self._timer.timeout.connect(self._tick)
        self._timer.start(INTERVAL_MS)
        self._tick()  # 立即探测一次

    def _tick(self) -> None:
        win = get_active_window()
        if win is None:
            return
        match = detect_anti_cheat(window=win.title, process=win.process)
        # 标题命中是弱信号:看攻略网页/直播/视频的标题里就带游戏名,
        # 据此翻转状态会让桌宠莫名消失。只认「游戏进程真的在跑」。
        if match is not None and match.matched_by != "process":
            match = None
        active = match is not None
        if active == self._last_active:
            return
        self._last_active = active
        if self._on_anti_cheat:
            self._on_anti_cheat(active, match)

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

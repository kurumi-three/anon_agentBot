"""周期应用本地隐私与免打扰设置；窗口信息不写入日志或发送给模型。"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QTimer

from personai.perception.desktop_privacy import PrivacyState, read_desktop_privacy

INTERVAL_MS = 2_000


class EnvAwarenessService:
    def __init__(self, on_privacy: Callable[[PrivacyState], None] | None = None) -> None:
        self._on_privacy = on_privacy
        self._timer: QTimer | None = None
        self._last_state: PrivacyState | None = None

    def start(self) -> None:
        if self._timer is not None:
            return
        self._timer = QTimer()
        self._timer.timeout.connect(self._tick)
        self._timer.start(INTERVAL_MS)
        self._tick()

    def _tick(self) -> None:
        state = read_desktop_privacy()
        if state == self._last_state:
            return
        self._last_state = state
        if self._on_privacy:
            self._on_privacy(state)

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        self._last_state = None

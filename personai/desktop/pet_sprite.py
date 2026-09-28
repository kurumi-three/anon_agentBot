"""Spritesheet based desktop pet widget."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, QRect, QElapsedTimer, QTimer, QPoint
from PySide6.QtGui import QCursor, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from personai.config import get_app_root


PET_ATLAS = {
    "width": 1536,
    "height": 1872,
    "columns": 8,
    "rows": 9,
    "cell_width": 192,
    "cell_height": 208,
}


@dataclass(frozen=True)
class PetAnimation:
    row: int
    frame_count: int
    durations_ms: tuple[int, ...]


ANIMATIONS: dict[str, PetAnimation] = {
    "idle": PetAnimation(0, 6, (280, 110, 110, 140, 140, 320)),
    "thinking": PetAnimation(1, 5, (180, 180, 180, 180, 280)),
    "cheerful": PetAnimation(2, 4, (140, 140, 140, 280)),
    "waving": PetAnimation(3, 4, (140, 140, 140, 280)),
    "serious": PetAnimation(4, 3, (300, 200, 300)),
    "jumping": PetAnimation(7, 5, (120, 120, 200, 120, 120)),
    "shy": PetAnimation(8, 6, (180, 160, 160, 220, 180, 260)),
}

ANIMATION_EVENT_MAP: dict[str, str] = {
    "idle": "default idle, app startup, animation restore",
    "thinking": "message sending, manual think action",
    "cheerful": "assistant reply complete, positive feedback",
    "waving": "mouse hover, chat open, manual greet action",
    "serious": "assistant reply failed, focused state",
    "jumping": "defined from spritesheet but intentionally not bound to UI events",
    "shy": "chat closed, mouse leaves after hover",
}


def _asset_path() -> Path:
    return get_app_root() / "personai" / "assets" / "doro-spritesheet.webp"


def _frame_at_time(animation: PetAnimation, elapsed_ms: int) -> int:
    frame_count = max(1, min(animation.frame_count, PET_ATLAS["columns"]))
    fallback = animation.durations_ms[-1] if animation.durations_ms else 100
    durations = [
        animation.durations_ms[i] if i < len(animation.durations_ms) else fallback
        for i in range(frame_count)
    ]
    total = sum(max(1, d) for d in durations)
    loop_time = elapsed_ms % total
    accumulated = 0
    for idx, duration in enumerate(durations):
        accumulated += max(1, duration)
        if loop_time < accumulated:
            return idx
    return frame_count - 1


class PetSprite(QWidget):
    """Animated Doro sprite. The widget also owns drag handling for the pet window."""

    def __init__(self, size: int, on_drag_window, on_click=None, on_context_menu=None) -> None:
        super().__init__()
        self._size = size
        self._on_drag_window = on_drag_window
        self._on_click = on_click
        self._on_context_menu = on_context_menu
        self._dragging = False
        self._moved = False
        self._press_pos: QPoint | None = None
        # 双击序列里紧跟其后的那次松开要跳过（与 Live2DPet 同一套手势）
        self._suppress_next_click = False
        self._animation_name = "idle"
        self._elapsed = QElapsedTimer()
        self._pixmap = QPixmap(str(_asset_path()))
        self._last_painted_frame: tuple[str, int] | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self._elapsed.start()
        self._timer.start()
        self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor))
        self.setFixedDisplaySize(size)

    def _tick(self) -> None:
        """30fps 心跳:只有动画帧号变了才请求重绘。

        idle 动画帧均持续 ~183ms,无条件 update() 意味着约 80% 的重绘
        画的是同一帧——半透明置顶分层窗上每次重绘都触发一次合成,
        这些是纯浪费的常驻 GPU/CPU 开销。
        """
        animation = ANIMATIONS.get(self._animation_name, ANIMATIONS["idle"])
        frame = _frame_at_time(animation, self._elapsed.elapsed())
        key = (self._animation_name, frame)
        if key != self._last_painted_frame:
            self.update()

    def hideEvent(self, event) -> None:  # noqa: N802
        # 隐藏(反作弊躲避/用户收起)期间停表,别每秒空醒 30 次
        self._timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        if not self._timer.isActive():
            self._timer.start()
        super().showEvent(event)

    def setFixedDisplaySize(self, size: int) -> None:
        self._size = size
        height = round(size * PET_ATLAS["cell_height"] / PET_ATLAS["cell_width"])
        self.setFixedSize(size, height)

    def set_animation(self, animation: str) -> None:
        if animation not in ANIMATIONS:
            animation = "idle"
        if animation == self._animation_name:
            return
        self._animation_name = animation
        self._elapsed.restart()
        self.update()

    @property
    def animation_name(self) -> str:
        return self._animation_name

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        if self._pixmap.isNull():
            return

        animation = ANIMATIONS.get(self._animation_name, ANIMATIONS["idle"])
        frame = _frame_at_time(animation, self._elapsed.elapsed())
        self._last_painted_frame = (self._animation_name, frame)
        col = max(0, min(frame, PET_ATLAS["columns"] - 1))
        row = max(0, min(animation.row, PET_ATLAS["rows"] - 1))
        source = QRect(
            col * PET_ATLAS["cell_width"],
            row * PET_ATLAS["cell_height"],
            PET_ATLAS["cell_width"],
            PET_ATLAS["cell_height"],
        )
        target = QRect(0, 0, self.width(), self.height())
        painter.drawPixmap(target, self._pixmap, source)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._moved = False
            self._press_pos = event.globalPosition().toPoint()
            self._on_drag_window(event.globalPosition().toPoint(), True)
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            pos = event.globalPosition().toPoint()
            if self._press_pos is not None:
                delta = pos - self._press_pos
                if abs(delta.x()) > 4 or abs(delta.y()) > 4:
                    self._moved = True
            # 超过阈值才真的挪窗：轻点/连点不拖，避免把桌宠甩出屏幕
            if self._moved:
                self._on_drag_window(pos, False)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        was_click = self._dragging and not self._moved
        self._dragging = False
        self._press_pos = None
        # 未真正移动时仍结束拖动手势，但不要用 release 坐标去 move 窗口
        self._on_drag_window(event.globalPosition().toPoint(), None)
        # 开关聊天走双击（与 Live2DPet 一致）；这里只负责收尾拖动手势
        _ = was_click
        self._suppress_next_click = False
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        """双击开关聊天，与 Live2DPet 保持同一套手势。

        Qt 的双击序列是 按下→松开→双击→松开，而 QWidget 默认把「双击」当成
        又一次按下——靠单击开关聊天时，双击会「开一次又关一次」，看起来毫无反应。
        """
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        self._suppress_next_click = True
        self._dragging = False
        self._press_pos = None
        self._on_drag_window(event.globalPosition().toPoint(), None)
        if self._on_click is not None:
            self._on_click()
        event.accept()

    def contextMenuEvent(self, event) -> None:
        if self._on_context_menu is not None:
            self._on_context_menu(event.globalPos())
            event.accept()

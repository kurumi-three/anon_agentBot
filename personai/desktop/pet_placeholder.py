"""Image-free desktop pet used when no Live2D model is available."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, QPoint
from PySide6.QtGui import QCursor, QPainter, QColor
from PySide6.QtWidgets import QWidget

from .drag_gesture import abort_drag_event, end_drag, left_button_down, poll_drag_release


class PetPlaceholder(QWidget):
    """Visible fallback with the same mouse controls as the Live2D pet."""

    def __init__(self, size: int, on_drag_window, on_click=None, on_context_menu=None) -> None:
        super().__init__()
        self._on_drag_window = on_drag_window
        self._on_click = on_click
        self._on_context_menu = on_context_menu
        self._dragging = False
        self._moved = False
        self._press_pos: QPoint | None = None
        self._no_button_ticks = 0
        self._suppress_next_click = False
        self._animation_name = "idle"
        # Poll only during a drag, to recover a lost mouse-release event.
        self._drag_timer = QTimer(self)
        self._drag_timer.setInterval(33)
        self._drag_timer.timeout.connect(self._poll_drag_release)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedDisplaySize(size)

    def event(self, event):
        abort_drag_event(self, event)
        if not getattr(self, '_dragging', False):
            self._stop_drag_polling()
        return super().event(event)

    def _stop_drag_polling(self) -> None:
        timer = getattr(self, '_drag_timer', None)
        if timer is not None:
            timer.stop()

    def _finish_drag(self, position=None) -> None:
        end_drag(self, position)
        self._stop_drag_polling()
        if self.cursor().shape() != Qt.CursorShape.PointingHandCursor:
            self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

    def _poll_drag_release(self) -> None:
        poll_drag_release(self)
        if not self._dragging:
            self._stop_drag_polling()

    def setFixedDisplaySize(self, size: int) -> None:
        size = max(48, int(size))
        self.setFixedSize(size, size)

    def set_animation(self, animation: str) -> None:
        # Shared window controls publish animation state to both pet types.
        self._animation_name = animation

    @property
    def animation_name(self) -> str:
        return self._animation_name

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(QColor('#ede7ff'))
        painter.setPen(QColor('#796497'))
        painter.drawRoundedRect(self.rect().adjusted(12, 12, -12, -12), 24, 24)
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, '桌宠')

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._no_button_ticks = 0
            self._moved = False
            self._press_pos = event.globalPosition().toPoint()
            self._drag_timer.start()
            self._on_drag_window(event.globalPosition().toPoint(), True)
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            if not event.buttons() & Qt.MouseButton.LeftButton or not left_button_down():
                self._finish_drag()
                event.accept()
                return
            pos = event.globalPosition().toPoint()
            if self._press_pos is not None:
                delta = pos - self._press_pos
                if abs(delta.x()) > 4 or abs(delta.y()) > 4:
                    self._moved = True
                    self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            # 超过阈值才真的挪窗：轻点/连点不拖，避免把桌宠甩出屏幕
            if self._moved:
                self._on_drag_window(pos, False)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        self._finish_drag(event.globalPosition().toPoint())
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
        self._finish_drag(event.globalPosition().toPoint())
        self._suppress_next_click = True
        if self._on_click is not None:
            self._on_click()
        event.accept()

    def contextMenuEvent(self, event) -> None:
        self._finish_drag()
        if self._on_context_menu is not None:
            self._on_context_menu(event.globalPos())
            event.accept()

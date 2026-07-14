"""轻量桌宠窗：桌面上一只能力帮手。

每只 AgentPet = 一个帮手的形象立绘 + 浮动气泡 + 右侧连接点。可在桌面任意拖动；
从右侧连接点拖出连线连到另一只帮手或委托卡即触发协作（连线/协作由 WorkspaceManager
+ ConnectionOverlay 驱动，这里只负责自身展示、拖动、暴露锚点、冒气泡）。

与主桌宠 PetWindow 的区别：极轻——无聊天面板、无一堆动画 timer，
右键菜单只作用于自己（绝不退应用）。形象用帮手自己的 avatar（MemberAvatar），
而不是固定的 Doro。
"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Qt, QPoint, QTimer, QEvent
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QLabel,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from .member_avatar import MemberAvatar

SPRITE_SIZE = 96
CONNECTOR_SIZE = 16
BUBBLE_MAX_W = 240
BUBBLE_HIDE_MS = 6000


class _ConnectorDot(QWidget):
    """桌宠右侧的连接点。在其上按下→拖动→释放发起「拉线」。

    三个回调交给 WorkspaceManager：开始/拖动中/释放，坐标都是屏幕全局。
    """

    def __init__(self, tint: str, on_start, on_move, on_release) -> None:
        super().__init__()
        self._tint = tint
        self._on_start = on_start
        self._on_move = on_move
        self._on_release = on_release
        self._active = False
        self.setFixedSize(CONNECTOR_SIZE, CONNECTOR_SIZE)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setToolTip("拖到另一只帮手或委托卡上协作")
        self.setStyleSheet(
            f"background:{tint}; border:2px solid white; border-radius:{CONNECTOR_SIZE // 2}px;"
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._active = True
            self._on_start(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._active:
            self._on_move(event.globalPosition().toPoint())
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if self._active and event.button() == Qt.MouseButton.LeftButton:
            self._active = False
            self._on_release(event.globalPosition().toPoint())
            event.accept()


class _SpeechBubble(QLabel):
    """桌宠上方的浮动气泡。照搬 _MemberColumn 的累积逻辑：start/append/finish。"""

    def __init__(self, tint: str, parent=None) -> None:
        super().__init__(parent)
        self._tint = tint
        self._text = ""
        self.setWordWrap(True)
        self.setMaximumWidth(BUBBLE_MAX_W)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setStyleSheet(
            f"background:#23232c; color:#f0f0f4; padding:7px 11px;"
            f"border-radius:11px; font-size:12.5px; border-left:3px solid {tint};"
        )
        self.setVisible(False)

    def start_turn(self) -> None:
        self._text = ""
        self.setText("▍")
        self.setVisible(True)

    def append_delta(self, text: str) -> None:
        self._text += text
        self.setText(self._text + "▍")

    def finish_turn(self, full: str) -> None:
        self.setText(full or self._text)
        self._text = self.text()

    def show_oneshot(self, text: str) -> None:
        """非流式直接显示一整段（如总结）。"""
        self._text = text
        self.setText(text)
        self.setVisible(True)


class AgentPet(QWidget):
    """桌面上的一只 AI 桌宠。"""

    def __init__(
        self,
        member: dict,
        *,
        on_moved: Optional[Callable[[], None]] = None,
        on_link_start: Optional[Callable[["AgentPet", QPoint], None]] = None,
        on_link_move: Optional[Callable[[QPoint], None]] = None,
        on_link_release: Optional[Callable[["AgentPet", QPoint], None]] = None,
        on_drag_moved: Optional[Callable[["AgentPet", QPoint], None]] = None,
        on_drag_released: Optional[Callable[["AgentPet", QPoint], None]] = None,
        on_close: Optional[Callable[["AgentPet"], None]] = None,
        on_disconnect: Optional[Callable[["AgentPet"], None]] = None,
    ) -> None:
        super().__init__()
        self.member = member
        self.agent_id = member["id"]
        self._tint = member.get("tint") or "#8cb4ff"
        self._on_moved = on_moved
        self._on_link_start = on_link_start
        self._on_link_move = on_link_move
        self._on_link_release = on_link_release
        self._on_drag_moved = on_drag_moved
        self._on_drag_released = on_drag_released
        self._on_close = on_close
        self._on_disconnect = on_disconnect

        self._drag_offset: QPoint | None = None
        self._hide_bubble_timer = QTimer(self)
        self._hide_bubble_timer.setSingleShot(True)
        self._hide_bubble_timer.timeout.connect(lambda: self.bubble.setVisible(False))

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(4)

        # 气泡（在立绘上方）
        self.bubble = _SpeechBubble(self._tint)
        outer.addWidget(self.bubble, 0, Qt.AlignmentFlag.AlignHCenter)

        # 立绘 + 名字 + 右侧连接点，用一个 host 承载
        host = QWidget()
        host.setStyleSheet("background:transparent;")
        from PySide6.QtWidgets import QHBoxLayout

        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)

        avatar_col = QVBoxLayout()
        avatar_col.setSpacing(2)
        self.avatar = MemberAvatar(self.member, size=SPRITE_SIZE)
        # 立绘承担拖动整窗
        self.avatar.installEventFilter(self)
        self.avatar.setCursor(Qt.CursorShape.OpenHandCursor)
        avatar_col.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignHCenter)
        name = QLabel(self.member.get("name", ""))
        name.setStyleSheet(
            f"color:{self._tint}; font-size:11px; font-weight:600;"
            "background:#1c1c24; border-radius:6px; padding:1px 6px;"
        )
        name.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        avatar_col.addWidget(name, 0, Qt.AlignmentFlag.AlignHCenter)
        row.addLayout(avatar_col)

        # 右侧连接点
        self.connector = _ConnectorDot(
            self._tint,
            self._link_start,
            self._link_move,
            self._link_release,
        )
        row.addWidget(self.connector, 0, Qt.AlignmentFlag.AlignVCenter)

        outer.addWidget(host)

    # —— 拖动整窗（立绘上） ——

    def eventFilter(self, watched, event) -> bool:
        if watched is self.avatar:
            et = event.type()
            if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                return True
            if et == QEvent.Type.MouseMove and self._drag_offset is not None:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                if self._on_moved:
                    self._on_moved()
                if self._on_drag_moved:
                    self._on_drag_moved(self, event.globalPosition().toPoint())
                return True
            if et == QEvent.Type.MouseButtonRelease:
                release_pos = event.globalPosition().toPoint()
                self._drag_offset = None
                self._clamp_to_screen()
                if self._on_moved:
                    self._on_moved()
                if self._on_drag_released:
                    self._on_drag_released(self, release_pos)
                return True
            if et == QEvent.Type.ContextMenu:
                self._show_menu(event.globalPos())
                return True
        return super().eventFilter(watched, event)

    def _clamp_to_screen(self) -> None:
        screen = QGuiApplication.screenAt(self.pos()) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        x = min(max(self.x(), geo.left()), geo.right() - self.width())
        y = min(max(self.y(), geo.top()), geo.bottom() - self.height())
        self.move(x, y)

    # —— 连接点回调透传给 manager ——

    def _link_start(self, global_pos: QPoint) -> None:
        if self._on_link_start:
            self._on_link_start(self, global_pos)

    def _link_move(self, global_pos: QPoint) -> None:
        if self._on_link_move:
            self._on_link_move(global_pos)

    def _link_release(self, global_pos: QPoint) -> None:
        if self._on_link_release:
            self._on_link_release(self, global_pos)

    # —— 锚点（屏幕坐标，供覆盖层画线） ——

    def anchor_point(self) -> QPoint:
        """立绘中心的屏幕坐标。"""
        c = self.avatar.geometry().center()
        return self.mapToGlobal(c)

    def connector_point(self) -> QPoint:
        """右侧连接点中心的屏幕坐标。"""
        c = self.connector.geometry().center()
        return self.mapToGlobal(c)

    # —— 气泡三件套（被 manager 的协作桥按 member_id 路由调用） ——

    def bubble_start(self) -> None:
        self._hide_bubble_timer.stop()
        self.bubble.start_turn()
        self._fit()

    def bubble_delta(self, text: str) -> None:
        self.bubble.append_delta(text)
        self._fit()

    def bubble_finish(self, full: str) -> None:
        self.bubble.finish_turn(full)
        self._fit()
        self._hide_bubble_timer.start(BUBBLE_HIDE_MS)

    def bubble_oneshot(self, text: str) -> None:
        self._hide_bubble_timer.stop()
        self.bubble.show_oneshot(text)
        self._fit()
        self._hide_bubble_timer.start(BUBBLE_HIDE_MS)

    def _fit(self) -> None:
        # 让窗口跟随气泡内容自适应大小，并保持锚点稳定。
        self.adjustSize()
        if self._on_moved:
            self._on_moved()

    # —— 右键菜单（仅 pet 作用域，绝不退应用） ——

    def _show_menu(self, global_pos) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu{background:#151720; color:#f7f8fb; border:1px solid #343846;"
            "border-radius:8px; padding:5px;}"
            "QMenu::item{padding:6px 18px 6px 12px; border-radius:5px;}"
            "QMenu::item:selected{background:#2a3040;}"
        )
        act_disc = menu.addAction("断开连接")
        act_disc.triggered.connect(lambda: self._on_disconnect and self._on_disconnect(self))
        act_close = menu.addAction("收起这只桌宠")
        act_close.triggered.connect(lambda: self._on_close and self._on_close(self))
        menu.exec(global_pos)

    def refresh_avatar(self) -> None:
        self.avatar.set_member(self.member)

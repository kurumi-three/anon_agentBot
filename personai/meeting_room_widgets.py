"""委托小屋画布控件：帮手、委托卡、侧栏项、画布。

从 meeting_panel 抽出，避免单文件过千行；MeetingPanel 仍负责编排与持久化。
"""
from __future__ import annotations

import threading
from typing import Optional

from PySide6.QtCore import QEvent, QMimeData, QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .member_avatar import MemberAvatar

MEMBER_MIME = "application/x-personai-member-id"
CANVAS_MIN_W = 640
CANVAS_MIN_H = 520
AGENT_W = 108
AGENT_H = 128
TASK_W = 390
TASK_H = 420

APP_BG = "#111118"
TOPBAR_BG = "#17131f"
SIDEBAR_BG = "#16141f"
CANVAS_BG = "#151923"
CANVAS_GRID = "#2a3240"
NODE_BG = "#1b1a2a"
NODE_TEXT = "#f8edf6"
MUTED_TEXT = "#8b96a8"


class _RoomSignals(QObject):
    speaker_start = Signal(str, str, str)     # task_id, member_id, name
    delta = Signal(str, str, str)             # task_id, member_id, text
    speaker_done = Signal(str, str, str)      # task_id, member_id, full
    summary = Signal(str, str)                # task_id, text
    error = Signal(str, str)                  # task_id, msg
    finished = Signal(str)                    # task_id


class _StopHandle:
    def __init__(self, stop: threading.Event) -> None:
        self._stop = stop

    def cancel(self) -> None:
        self._stop.set()


class _MemberDragItem(QWidget):
    """左侧帮手项，可拖到委托卡上。"""

    def __init__(self, member: dict, on_add) -> None:
        super().__init__()
        self.member = member
        self._on_add = on_add
        self._press_pos: QPoint | None = None
        self.setFixedHeight(66)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setStyleSheet(
            "QWidget{background:#211b2a; border:1px solid #3b304a; border-radius:8px;}"
            "QWidget:hover{background:#282036; border-color:#d06fa9;}"
        )

        root = QHBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(8)
        root.addWidget(MemberAvatar(member, size=42), 0)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        name = QLabel(member.get("name", ""))
        name.setStyleSheet("color:#eef4ff; font-size:12.5px; font-weight:800; border:none; background:transparent;")
        description = QLabel(
            self._clip(
                member.get("description") or member.get("persona") or "可以处理委托的帮手",
                38,
            )
        )
        description.setStyleSheet("color:#b0a6b8; font-size:10.5px; border:none; background:transparent;")
        text_col.addWidget(name)
        text_col.addWidget(description)
        root.addLayout(text_col, 1)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press_pos is None:
            return
        if (event.position().toPoint() - self._press_pos).manhattanLength() < QApplication.startDragDistance():
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(MEMBER_MIME, self.member["id"].encode("utf-8"))
        drag.setMimeData(mime)
        drag.setPixmap(self.grab())
        drag.exec(Qt.DropAction.CopyAction)
        self._press_pos = None

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self._on_add(self.member["id"], None)
        event.accept()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = QMenu(self)
        act_add = menu.addAction("加入委托小屋")
        act_add.triggered.connect(lambda: self._on_add(self.member["id"], None))
        menu.exec(event.globalPos())

    def _clip(self, text: str, limit: int) -> str:
        value = " ".join((text or "").split())
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 3)] + "..."


class _ConnectorDot(QWidget):
    def __init__(self, tint: str, on_start, on_move, on_release) -> None:
        super().__init__()
        self._on_start = on_start
        self._on_move = on_move
        self._on_release = on_release
        self._active = False
        self.setFixedSize(14, 14)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setToolTip("拖到委托卡上加入")
        self.setStyleSheet(
            f"background:{tint}; border:2px solid #f4d5e7; border-radius:7px;"
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._active = True
            self._on_start(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._active:
            self._on_move(event.globalPosition().toPoint())
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._active and event.button() == Qt.MouseButton.LeftButton:
            self._active = False
            self._on_release(event.globalPosition().toPoint())
            event.accept()


class _RoomAgent(QWidget):
    """委托小屋里的能力帮手。"""

    def __init__(
        self,
        member: dict,
        on_moved,
        on_link_start,
        on_link_move,
        on_link_release,
        on_remove,
        on_drop,
    ) -> None:
        super().__init__()
        self.member = member
        self.member_id = member["id"]
        self._tint = member.get("tint") or "#8cb4ff"
        self._on_moved = on_moved
        self._on_remove = on_remove
        self._on_drop = on_drop
        self._drag_offset: QPoint | None = None
        self._bubble_text = ""
        self.setFixedSize(AGENT_W, AGENT_H)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setObjectName("roomAgent")
        self.setStyleSheet(
            f"QWidget#roomAgent{{background:#1c1824; border:1px solid #3a2f46;"
            f"border-left:3px solid {self._tint}; border-radius:8px;}}"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(7, 7, 7, 7)
        root.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(MemberAvatar(member, size=44), 0, Qt.AlignmentFlag.AlignLeft)
        top.addStretch(1)
        self.connector = _ConnectorDot(
            self._tint,
            lambda p: on_link_start(self.member_id, p),
            on_link_move,
            lambda p: on_link_release(self.member_id, p),
        )
        top.addWidget(self.connector, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(top)

        self.name_label = QLabel(member.get("name", ""))
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.name_label.setStyleSheet("color:#f4edf7; font-size:11.5px; font-weight:800;")
        root.addWidget(self.name_label)

        self.state_label = QLabel("等待")
        self.state_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state_label.setStyleSheet(
            "background:#17131f; color:#b0a6b8; border:1px solid #3b304a;"
            "border-radius:7px; padding:1px 5px; font-size:10px;"
        )
        root.addWidget(self.state_label)

        self.bubble = QLabel("")
        self.bubble.setWordWrap(True)
        self.bubble.setFixedHeight(24)
        self.bubble.setStyleSheet("color:#d8d0df; font-size:10px;")
        root.addWidget(self.bubble)

    def center_point(self) -> QPoint:
        return self.pos() + QPoint(self.width() // 2, self.height() // 2)

    def set_state(self, state: str, detail: str = "") -> None:
        tones = {
            "等待": ("#17131f", "#b0a6b8", "#3b304a"),
            "执行中": ("#2b1a34", "#ffc5e4", "#d06fa9"),
            "完成": ("#0d2a20", "#7fe0a8", "#245b43"),
            "出错": ("#2d1218", "#ff8b8b", "#65313a"),
        }
        bg, fg, border = tones.get(state, tones["等待"])
        self.state_label.setText(detail or state)
        self.state_label.setStyleSheet(
            f"background:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:7px; padding:1px 5px; font-size:10px; font-weight:700;"
        )

    def start_turn(self) -> None:
        self._bubble_text = ""
        self.set_state("执行中")
        self.bubble.setText("▍")

    def append_delta(self, text: str) -> None:
        self._bubble_text += text
        self.bubble.setText(self._clip(self._bubble_text, 36) + "▍")

    def finish_turn(self, text: str) -> None:
        self._bubble_text = text or self._bubble_text
        self.set_state("完成")
        self.bubble.setText(self._clip(self._bubble_text, 40))

    def show_error(self, text: str) -> None:
        self.set_state("出错")
        self.bubble.setText(self._clip(text, 40))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            parent = self.parentWidget()
            if parent is not None:
                parent_pos = parent.mapFromGlobal(event.globalPosition().toPoint())
                self._drag_offset = parent_pos - self.pos()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is None:
            return
        parent = self.parentWidget()
        if parent is None:
            return
        parent_pos = parent.mapFromGlobal(event.globalPosition().toPoint())
        self.move(self._bounded(parent_pos - self._drag_offset))
        self._on_moved()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        release_pos = event.globalPosition().toPoint()
        self._drag_offset = None
        self._on_drop(self.member_id, release_pos, self.geometry())
        event.accept()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = QMenu(self)
        act_remove = menu.addAction("离开委托")
        act_remove.triggered.connect(lambda: self._on_remove(self.member_id))
        menu.exec(event.globalPos())

    def _bounded(self, pos: QPoint) -> QPoint:
        parent = self.parentWidget()
        if parent is None:
            return pos
        return QPoint(
            min(max(0, pos.x()), max(0, parent.width() - self.width())),
            min(max(0, pos.y()), max(0, parent.height() - self.height())),
        )

    def _clip(self, text: str, limit: int) -> str:
        value = " ".join((text or "").split())
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 3)] + "..."


class _RoomTaskCard(QWidget):
    """委托小屋里的委托卡。"""

    def __init__(self, task_id: str, on_start, on_stop, on_remove, on_moved, on_remember) -> None:
        super().__init__()
        self.task_id = task_id
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_remove = on_remove
        self._on_moved = on_moved
        self._on_remember = on_remember
        self._drag_offset: QPoint | None = None
        self._running = False
        self._result = ""
        self._linked_count = 0
        self._selected = False
        self._status = "pending"
        self._live_text = ""
        self._current_speaker = ""
        self._linked_members: list[dict] = []
        self._member_states: dict[str, str] = {}
        self.setFixedSize(TASK_W, TASK_H)
        self.setObjectName("roomTask")
        self._apply_card_style()

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 10)
        root.setSpacing(7)

        self.header = QWidget()
        self.header.setCursor(Qt.CursorShape.OpenHandCursor)
        head = QHBoxLayout(self.header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.status_label = QLabel("待开始")
        self.status_label.setStyleSheet(
            "background:#271f33; color:#d8d0df; border:1px solid #4a395b;"
            "border-radius:7px; padding:2px 7px; font-size:10.5px; font-weight:800;"
        )
        head.addWidget(self.status_label)
        head.addStretch(1)
        close_btn = QPushButton("×")
        close_btn.setFixedSize(24, 22)
        close_btn.setStyleSheet(
            "QPushButton{background:#271f33; color:#b0a6b8; border:1px solid #4a395b;"
            "border-radius:7px; padding:0; font-weight:800;}"
            "QPushButton:hover{background:#2d1218; color:#ff8b8b; border-color:#65313a;}"
        )
        close_btn.clicked.connect(lambda: self._on_remove(self.task_id))
        head.addWidget(close_btn)
        root.addWidget(self.header)

        self.title_input = QLineEdit()
        self.title_input.setPlaceholderText("委托标题")
        self.title_input.textChanged.connect(self._refresh_start_enabled)
        root.addWidget(self.title_input)

        self.desc_input = QPlainTextEdit()
        self.desc_input.setPlaceholderText("想让她帮你做什么？可以写目标、边界、期望结果")
        self.desc_input.setFixedHeight(66)
        self.desc_input.textChanged.connect(self._refresh_start_enabled)
        root.addWidget(self.desc_input)

        self.linked_label = QLabel("还没叫帮手")
        self.linked_label.setWordWrap(True)
        self.linked_label.setStyleSheet(
            "background:#17131f; color:#b0a6b8; border:1px solid #3b304a;"
            "border-radius:7px; padding:4px 7px; font-size:10.5px;"
        )
        root.addWidget(self.linked_label)

        self.partner_strip = QWidget()
        self.partner_strip.setFixedHeight(42)
        self.partner_strip.setStyleSheet(
            "background:#17131f; border:1px solid #3b304a; border-radius:8px;"
        )
        self.partner_layout = QHBoxLayout(self.partner_strip)
        self.partner_layout.setContentsMargins(7, 5, 7, 5)
        self.partner_layout.setSpacing(6)
        self.partner_note = QLabel("把帮手拖到卡片上")
        self.partner_note.setStyleSheet("color:#8f849c; font-size:11px; background:transparent;")
        self.partner_layout.addWidget(self.partner_note)
        self.partner_layout.addStretch(1)
        root.addWidget(self.partner_strip)

        self.progress_label = QLabel("等待填写委托")
        self.progress_label.setWordWrap(True)
        self.progress_label.setStyleSheet(
            "background:#17131f; color:#8f849c; border:1px solid #3b304a;"
            "border-radius:7px; padding:4px 7px; font-size:10.5px;"
        )
        root.addWidget(self.progress_label)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(7)
        self.start_btn = QPushButton("开始委托")
        self.start_btn.setStyleSheet(
            "QPushButton{background:#b84d8a; color:#ffffff; border:1px solid #d06fa9;"
            "border-radius:8px; padding:6px 12px; font-size:12px; font-weight:800;}"
            "QPushButton:hover{background:#ca5d9c; border-color:#f2a7d1;}"
            "QPushButton:disabled{background:#271f33; border-color:#3b304a; color:#6f637b;}"
        )
        self.start_btn.clicked.connect(self._toggle)
        actions.addWidget(self.start_btn)
        self.copy_btn = QPushButton("复制")
        self.copy_btn.setEnabled(False)
        self.copy_btn.clicked.connect(self._copy_result)
        self.copy_btn.setStyleSheet(
            "QPushButton{background:#17131f; color:#cfc6d6; border:1px solid #3b304a;"
            "border-radius:8px; padding:6px 10px; font-size:12px; font-weight:700;}"
            "QPushButton:hover{background:#211b2a; color:#f4edf7; border-color:#6f567d;}"
            "QPushButton:disabled{color:#655b6f; border-color:#30283b;}"
        )
        actions.addWidget(self.copy_btn)
        self.remember_btn = QPushButton("存入记忆")
        self.remember_btn.setEnabled(False)
        self.remember_btn.clicked.connect(lambda: self._on_remember(self.task_id, self.task_text(), self._result))
        self.remember_btn.setStyleSheet(self.copy_btn.styleSheet())
        actions.addWidget(self.remember_btn)
        root.addLayout(actions)

        self.result_box = QPlainTextEdit()
        self.result_box.setReadOnly(True)
        self.result_box.setFixedHeight(64)
        self.result_box.setPlaceholderText("委托结果会写在这里")
        root.addWidget(self.result_box)

        self.header.installEventFilter(self)
        self._refresh_start_enabled()

    def anchor_point(self) -> QPoint:
        return self.pos() + QPoint(14, self.height() // 2)

    def task_text(self) -> str:
        title = self.title_input.text().strip()
        desc = self.desc_input.toPlainText().strip()
        if title and desc:
            return title + "\n\n" + desc
        return title or desc

    def display_title(self) -> str:
        return self.title_input.text().strip() or "未命名委托"

    def status_kind(self) -> str:
        return self._status

    def status_text(self) -> str:
        return self.status_label.text().strip() or "待开始"

    def list_summary(self) -> str:
        if self._status in {"done", "error"}:
            return self._result
        if self._status == "running":
            return self._live_text
        return ""

    def set_selected(self, selected: bool) -> None:
        if self._selected == selected:
            return
        self._selected = selected
        self._apply_card_style()

    def set_linked_members(self, members: list[dict]) -> None:
        self._linked_members = list(members)
        valid_ids = {m.get("id") for m in members}
        self._member_states = {
            mid: state for mid, state in self._member_states.items() if mid in valid_ids
        }
        default_state = "waiting" if self._running else "idle"
        for member in members:
            self._member_states.setdefault(member.get("id", ""), default_state)
        self._linked_count = len(members)
        if not members:
            self.linked_label.setText("还没叫帮手")
            self.linked_label.setStyleSheet(
                "background:#17131f; color:#b0a6b8; border:1px solid #3b304a;"
                "border-radius:7px; padding:4px 7px; font-size:10.5px;"
            )
        else:
            names = "、".join(m.get("name", "") for m in members)
            self.linked_label.setText(f"{len(members)} 个帮手会一起处理：{names}")
            self.linked_label.setStyleSheet(
                "background:#0d2a20; color:#7fe0a8; border:1px solid #245b43;"
                "border-radius:7px; padding:4px 7px; font-size:10.5px;"
            )
        if not self._running:
            self.set_progress("等待开始" if members and self.task_text() else "等待填写委托")
        self._refresh_partner_strip(members)
        self._refresh_start_enabled()

    def set_member_state(self, member_id: str, state: str) -> None:
        if not member_id:
            return
        if member_id not in self._member_states:
            self._member_states[member_id] = state
        else:
            self._member_states[member_id] = state
        self._refresh_partner_strip(self._linked_members)

    def set_all_member_states(self, state: str) -> None:
        for member in self._linked_members:
            member_id = member.get("id", "")
            if member_id:
                self._member_states[member_id] = state
        self._refresh_partner_strip(self._linked_members)

    def _refresh_partner_strip(self, members: list[dict]) -> None:
        while self.partner_layout.count():
            item = self.partner_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        if not members:
            self.partner_note = QLabel("把帮手拖到卡片上")
            self.partner_note.setStyleSheet("color:#8f849c; font-size:11px; background:transparent;")
            self.partner_layout.addWidget(self.partner_note)
            self.partner_layout.addStretch(1)
            return
        for member in members[:5]:
            state = self._member_states.get(member.get("id", ""), "idle")
            chip = QWidget()
            border = self._member_state_tone(state)[2]
            chip.setStyleSheet(f"background:#211b2a; border:1px solid {border}; border-radius:13px;")
            chip_l = QHBoxLayout(chip)
            chip_l.setContentsMargins(4, 2, 7, 2)
            chip_l.setSpacing(4)
            chip_l.addWidget(MemberAvatar(member, size=24))
            dot = QLabel("")
            dot.setFixedSize(8, 8)
            dot.setToolTip(self._member_state_text(state))
            dot.setStyleSheet(self._member_state_dot_style(state))
            chip_l.addWidget(dot)
            name = QLabel(member.get("name", ""))
            name.setFixedWidth(48)
            name.setToolTip(member.get("name", ""))
            name.setStyleSheet("color:#f4edf7; font-size:10.5px; background:transparent; border:none;")
            chip_l.addWidget(name)
            self.partner_layout.addWidget(chip)
        if len(members) > 5:
            more = QLabel(f"+{len(members) - 5}")
            more.setStyleSheet(
                "background:#211b2a; color:#ffc5e4; border:1px solid #3b304a;"
                "border-radius:11px; padding:3px 8px; font-size:10.5px; font-weight:800;"
            )
            self.partner_layout.addWidget(more)
        self.partner_layout.addStretch(1)

    def _member_state_tone(self, state: str) -> tuple[str, str, str]:
        tones = {
            "idle": ("#17131f", "#8f849c", "#3b304a"),
            "waiting": ("#17131f", "#b0a6b8", "#4a395b"),
            "active": ("#2b1a34", "#ffc5e4", "#d06fa9"),
            "done": ("#0d2a20", "#7fe0a8", "#245b43"),
            "error": ("#2d1218", "#ff8b8b", "#65313a"),
            "stopped": ("#101a2a", "#8b96a8", "#263347"),
        }
        return tones.get(state, tones["idle"])

    def _member_state_dot_style(self, state: str) -> str:
        _bg, fg, border = self._member_state_tone(state)
        return f"background:{fg}; border:1px solid {border}; border-radius:4px;"

    def _member_state_text(self, state: str) -> str:
        return {
            "idle": "待开始",
            "waiting": "等待",
            "active": "正在帮忙",
            "done": "已完成",
            "error": "出错",
            "stopped": "已停止",
        }.get(state, "待开始")

    def begin_running(self, multi: bool) -> None:
        self._running = True
        self._status = "running"
        self._result = ""
        self._live_text = ""
        self._current_speaker = ""
        self.result_box.clear()
        self.result_box.setPlaceholderText("帮手的处理过程会显示在这里")
        self.title_input.setReadOnly(True)
        self.desc_input.setReadOnly(True)
        self.copy_btn.setEnabled(False)
        self.remember_btn.setEnabled(False)
        self.start_btn.setText("停止")
        self.status_label.setText("一起帮忙中" if multi else "帮忙中")
        self.status_label.setStyleSheet(
            "background:#2b1a34; color:#ffc5e4; border:1px solid #d06fa9;"
            "border-radius:7px; padding:2px 7px; font-size:10.5px; font-weight:800;"
        )
        self.set_all_member_states("waiting")
        self.set_progress("等待帮手开始处理")

    def set_stopping(self) -> None:
        self.start_btn.setText("停止中")
        self.start_btn.setEnabled(False)
        self.status_label.setText("停止中")
        self.set_all_member_states("stopped")
        self.set_progress("正在停止委托")

    def finish(self, text: str) -> None:
        self._running = False
        self._status = "done"
        self._result = text or ""
        self._live_text = ""
        self._current_speaker = ""
        self.result_box.setPlainText(self._result)
        self.title_input.setReadOnly(False)
        self.desc_input.setReadOnly(False)
        self.status_label.setText("已完成")
        self.status_label.setStyleSheet(
            "background:#0d2a20; color:#7fe0a8; border:1px solid #245b43;"
            "border-radius:7px; padding:2px 7px; font-size:10.5px; font-weight:800;"
        )
        self.start_btn.setText("重新开始")
        self.copy_btn.setEnabled(bool(self._result))
        self.remember_btn.setEnabled(bool(self._result))
        self.set_all_member_states("done")
        self.set_progress("结果已整理完成")
        self._refresh_start_enabled()

    def fail(self, msg: str) -> None:
        self._running = False
        self._status = "error"
        self._result = msg or ""
        self._live_text = ""
        self._current_speaker = ""
        self.result_box.setPlainText(msg)
        self.title_input.setReadOnly(False)
        self.desc_input.setReadOnly(False)
        self.status_label.setText("出错")
        self.status_label.setStyleSheet(
            "background:#2d1218; color:#ff8b8b; border:1px solid #65313a;"
            "border-radius:7px; padding:2px 7px; font-size:10.5px; font-weight:800;"
        )
        self.start_btn.setText("重试")
        self.copy_btn.setEnabled(bool(self._result))
        self.remember_btn.setEnabled(False)
        self.set_all_member_states("error")
        self.set_progress("委托处理出错")
        self._refresh_start_enabled()

    def reset_after_cancel(self) -> None:
        self._running = False
        self._status = "pending"
        self._live_text = ""
        self._current_speaker = ""
        self.title_input.setReadOnly(False)
        self.desc_input.setReadOnly(False)
        self.status_label.setText("已停止")
        self.status_label.setStyleSheet(
            "background:#101a2a; color:#8b96a8; border:1px solid #263347;"
            "border-radius:7px; padding:2px 7px; font-size:10.5px; font-weight:800;"
        )
        self.start_btn.setText("开始委托")
        self.set_all_member_states("stopped")
        self.set_progress("委托已停止")
        self._refresh_start_enabled()

    def set_progress(self, text: str) -> None:
        value = (text or "").strip() or "等待填写委托"
        self.progress_label.setText(value)
        running = self._status == "running"
        color = "#ffc5e4" if running else "#8f849c"
        border = "#d06fa9" if running else "#3b304a"
        bg = "#2b1a34" if running else "#17131f"
        self.progress_label.setStyleSheet(
            f"background:{bg}; color:{color}; border:1px solid {border};"
            "border-radius:7px; padding:4px 7px; font-size:10.5px;"
        )

    def start_live_turn(self, name: str) -> None:
        self._current_speaker = name or "帮手"
        self._live_text = ""
        self.set_progress(f"当前：{self._current_speaker} 正在帮忙")
        self.result_box.setPlainText(f"{self._current_speaker}：")

    def append_live_delta(self, text: str) -> None:
        if not self._running:
            return
        self._live_text += text
        speaker = self._current_speaker or "帮手"
        self.result_box.setPlainText(f"{speaker}：{self._clip(self._live_text, 260)}▍")

    def finish_live_turn(self, name: str, text: str) -> None:
        speaker = name or self._current_speaker or "帮手"
        self._live_text = text or self._live_text
        self.set_progress(f"{speaker} 已完成，等待整理结果")
        if self._running:
            self.result_box.setPlainText(f"{speaker}：{self._clip(self._live_text, 260)}")

    def eventFilter(self, watched, event) -> bool:
        if watched is self.header:
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                parent = self.parentWidget()
                if parent is not None:
                    parent_pos = parent.mapFromGlobal(event.globalPosition().toPoint())
                    self._drag_offset = parent_pos - self.pos()
                return True
            if event.type() == QEvent.Type.MouseMove and self._drag_offset is not None:
                parent = self.parentWidget()
                if parent is not None:
                    parent_pos = parent.mapFromGlobal(event.globalPosition().toPoint())
                    self.move(self._bounded(parent_pos - self._drag_offset))
                    self._on_moved()
                return True
            if event.type() == QEvent.Type.MouseButtonRelease:
                self._drag_offset = None
                self._on_moved()
                return True
        return super().eventFilter(watched, event)

    def _toggle(self) -> None:
        if self._running:
            self._on_stop(self.task_id)
        else:
            self._on_start(self.task_id)

    def _refresh_start_enabled(self) -> None:
        if self._running:
            self.start_btn.setEnabled(True)
            return
        self.start_btn.setEnabled(self._linked_count > 0 and bool(self.task_text()))

    def _copy_result(self) -> None:
        if self._result:
            QApplication.clipboard().setText(self._result)

    def _clip(self, text: str, limit: int) -> str:
        value = " ".join((text or "").split())
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 3)] + "..."

    def _apply_card_style(self) -> None:
        border = "#f2a7d1" if self._selected else "#815472"
        width = 2 if self._selected else 1
        self.setStyleSheet(
            f"QWidget#roomTask{{background:{NODE_BG}; border:{width}px solid {border};"
            "border-radius:8px;}"
            "QLineEdit{background:#151923; border:1px solid #334257; border-radius:7px;"
            f"padding:6px 8px; color:{NODE_TEXT}; font-size:13px; font-weight:800;}}"
            "QLineEdit:focus{border-color:#d06fa9;}"
            "QPlainTextEdit{background:#151923; border:1px solid #334257; border-radius:7px;"
            "padding:7px 8px; color:#b8c7dc; font-size:11.5px;}"
            "QPlainTextEdit:focus{border-color:#d06fa9;}"
        )

    def _bounded(self, pos: QPoint) -> QPoint:
        parent = self.parentWidget()
        if parent is None:
            return pos
        return QPoint(
            min(max(0, pos.x()), max(0, parent.width() - self.width())),
            min(max(0, pos.y()), max(0, parent.height() - self.height())),
        )


class _TaskListItem(QWidget):
    """左侧委托列表项。"""

    def __init__(self, task_id: str, on_select) -> None:
        super().__init__()
        self.task_id = task_id
        self._on_select = on_select
        self.setFixedHeight(58)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        root = QHBoxLayout(self)
        root.setContentsMargins(8, 7, 8, 7)
        root.setSpacing(8)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(3)
        self.title_label = QLabel("")
        self.title_label.setStyleSheet("background:transparent; color:#f4edf7; font-size:11.5px; font-weight:800;")
        self.title_label.setToolTip("")
        self.meta_label = QLabel("")
        self.meta_label.setStyleSheet("background:transparent; color:#8f849c; font-size:10px;")
        text_col.addWidget(self.title_label)
        text_col.addWidget(self.meta_label)
        root.addLayout(text_col, 1)

        self.status_label = QLabel("")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setFixedHeight(22)
        root.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.update_view("未命名委托", "pending", "待开始", "", False)

    def update_view(
        self,
        title: str,
        status: str,
        status_text: str,
        summary: str,
        selected: bool,
    ) -> None:
        self.title_label.setText(self._clip(title or "未命名委托", 12))
        self.title_label.setToolTip(title or "未命名委托")
        summary_text = self._clip(summary, 18)
        if summary_text:
            self.meta_label.setText(("当前 · " if selected else "") + summary_text)
        else:
            self.meta_label.setText("当前选中" if selected else "点击定位")
        bg = "#2b1a34" if selected else "#211b2a"
        border = "#d06fa9" if selected else "#3b304a"
        self.setStyleSheet(
            f"QWidget{{background:{bg}; border:1px solid {border}; border-radius:8px;}}"
            "QLabel{border:none;}"
        )
        tones = {
            "pending": ("#271f33", "#d8d0df", "#4a395b"),
            "running": ("#2b1a34", "#ffc5e4", "#d06fa9"),
            "done": ("#0d2a20", "#7fe0a8", "#245b43"),
            "error": ("#2d1218", "#ff8b8b", "#65313a"),
        }
        pill_bg, pill_fg, pill_border = tones.get(status, tones["pending"])
        self.status_label.setText(self._clip(status_text, 5))
        self.status_label.setStyleSheet(
            f"background:{pill_bg}; color:{pill_fg}; border:1px solid {pill_border};"
            "border-radius:7px; padding:1px 6px; font-size:10px; font-weight:800;"
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_select(self.task_id)
            event.accept()
            return
        super().mousePressEvent(event)

    def _clip(self, text: str, limit: int) -> str:
        value = " ".join((text or "").split())
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 3)] + "..."


class _MiniMap(QWidget):
    def __init__(self, panel, parent=None) -> None:
        super().__init__(parent)
        self._panel = panel
        self.setFixedSize(178, 138)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#1b3354"), 1))
        p.setBrush(QColor("#09162a"))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 10, 10)

        viewport = self.rect().adjusted(24, 20, -24, -20)
        p.setPen(QPen(QColor("#234268"), 1))
        p.setBrush(QColor("#142844"))
        p.drawRect(viewport)

        canvas = self._panel.canvas
        sx = viewport.width() / max(1, canvas.width())
        sy = viewport.height() / max(1, canvas.height())

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#4a9de8"))
        for task in self._panel.tasks.values():
            r = task.geometry()
            mini = QRect(
                viewport.left() + int(r.x() * sx),
                viewport.top() + int(r.y() * sy),
                max(5, int(r.width() * sx)),
                max(4, int(r.height() * sy)),
            )
            p.drawRect(mini)

        p.setBrush(QColor("#7fe0a8"))
        for agent in self._panel.agents.values():
            c = agent.center_point()
            p.drawEllipse(
                viewport.left() + int(c.x() * sx) - 2,
                viewport.top() + int(c.y() * sy) - 2,
                4,
                4,
            )


class _RoomCanvas(QWidget):
    """委托小屋画布，承载帮手和委托卡。"""

    def __init__(self, panel) -> None:
        super().__init__()
        self._panel = panel
        self._preview: tuple[QPoint, QPoint] | None = None
        self.setAcceptDrops(True)
        self.setMinimumSize(CANVAS_MIN_W, CANVAS_MIN_H)
        self.setObjectName("roomCanvas")
        self.setStyleSheet(f"background:{CANVAS_BG}; border:none;")

        self.stats_badge = QLabel("0 帮手 · 0 委托", self)
        self.stats_badge.setStyleSheet(
            "background:#0f1118; color:#a9b5c8; border:1px solid #232838;"
            "border-radius:8px; padding:8px 13px; font-size:12px; font-weight:700;"
        )

        self.zoom_in_btn = QPushButton("+", self)
        self.zoom_out_btn = QPushButton("-", self)
        self.fit_btn = QPushButton("⌗", self)
        for btn in (self.zoom_in_btn, self.zoom_out_btn, self.fit_btn):
            btn.setFixedSize(40, 40)
            btn.setStyleSheet(
                "QPushButton{background:#0d1728; color:#8da4c3; border:1px solid #243755;"
                "border-radius:10px; font-size:22px; font-weight:300; padding:0;}"
                "QPushButton:hover{background:#13233a; color:#dbeafe; border-color:#4a9de8;}"
            )

        self.minimap = _MiniMap(panel, self)
        self.stats_badge.setVisible(False)
        self.zoom_in_btn.setVisible(False)
        self.zoom_out_btn.setVisible(False)
        self.fit_btn.setVisible(False)
        self.minimap.setVisible(False)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(MEMBER_MIME):
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(MEMBER_MIME):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        if not event.mimeData().hasFormat(MEMBER_MIME):
            return
        member_id = bytes(event.mimeData().data(MEMBER_MIME)).decode("utf-8")
        self._panel.add_member_to_room(member_id, event.position().toPoint())
        event.acceptProposedAction()

    def set_preview(self, start: Optional[QPoint], end: Optional[QPoint]) -> None:
        self._preview = (start, end) if start is not None and end is not None else None
        self.update()

    def set_counts(self, agents: int, tasks: int, links: int) -> None:
        self.stats_badge.setText(f"{agents} 帮手 · {tasks} 委托 · {links} 已加入")
        self.stats_badge.adjustSize()
        self._position_overlays()
        self.minimap.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_overlays()

    def _position_overlays(self) -> None:
        margin = 18
        self.stats_badge.move(max(margin, self.width() - self.stats_badge.width() - margin), margin)
        x = margin + 28
        y = max(margin, self.height() - 162)
        self.zoom_in_btn.move(x, y)
        self.zoom_out_btn.move(x, y + 52)
        self.fit_btn.move(x, y + 104)
        self.minimap.move(
            max(margin, self.width() - self.minimap.width() - 28),
            max(margin, self.height() - self.minimap.height() - 24),
        )
        for widget in (self.stats_badge, self.zoom_in_btn, self.zoom_out_btn, self.fit_btn, self.minimap):
            widget.raise_()

    def task_at_global(self, global_pos: QPoint) -> Optional[str]:
        pos = self.mapFromGlobal(global_pos)
        for task_id, card in reversed(list(self._panel.tasks.items())):
            if card.geometry().contains(pos):
                return task_id
        return None

    def task_intersecting_rect(self, rect: QRect) -> Optional[str]:
        for task_id, card in reversed(list(self._panel.tasks.items())):
            if card.geometry().intersects(rect):
                return task_id
        return None

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(CANVAS_BG))

        grid_pen = QPen(QColor(CANVAS_GRID))
        grid_pen.setWidth(1)
        p.setPen(grid_pen)
        step = 46
        for x in range(18, self.width(), step):
            for y in range(26, self.height(), step):
                p.drawPoint(x, y)

        if self._preview is not None:
            start, end = self._preview
            preview_pen = QPen(QColor("#f4b740"))
            preview_pen.setWidth(2)
            preview_pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(preview_pen)
            p.drawLine(start, end)



"""桌面委托卡。

委托和桌宠一样是桌面上的一等实体。用户在卡上写
委托、把桌宠的连接点拖到卡上挂载、点「开始委托」；结果（单帮手执行产出或多帮手协作
总结）落回卡片的结果区，可存入长期记忆。

这里只负责展示/编辑/拖动/暴露锚点;挂宠、启动、桥接编排都在 WorkspaceManager
(与 AgentPet 的分工一致)。窗口配方与 AgentPet 相同:frameless + 置顶 + Tool +
半透明,深色卡片语言(#23232c 卡、#8cb4ff 蓝、#f4d06f 金)。
"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Qt, QEvent, QPoint
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

CARD_WIDTH = 300
_RESULT_PREVIEW_LIMIT = 360

# 状态 → (中文标签, pill bg, pill fg, pill border)
_STATUS_TONES = {
    "pending": ("待开始", "#252936", "#aeb5c8", "#44495a"),
    "running": ("帮忙中", "#2b1a34", "#ffc5e4", "#d06fa9"),
    "done": ("已完成", "#243329", "#7fe0a8", "#2e4938"),
    "error": ("出错", "#3a2428", "#ff6b6b", "#5a3338"),
}

_SMALL_BTN_STYLE = (
    "QPushButton{background:#17131f; color:#cfc6d6; border:1px solid #3b304a;"
    "border-radius:7px; padding:3px 10px; font-size:10.5px;}"
    "QPushButton:hover{background:#211b2a; color:#f8edf6; border-color:#d06fa9;}"
    "QPushButton:disabled{background:#23232c; color:#5a5a66; border-color:#34343f;}"
)

_START_BTN_STYLE = (
    "QPushButton{background:#b84d8a; color:#ffffff; border:1px solid #d06fa9;"
    "border-radius:8px; padding:6px; font-size:12px; font-weight:700;}"
    "QPushButton:hover{background:#ca5d9c; border-color:#f2a7d1;}"
    "QPushButton:disabled{background:#23232c; color:#626276; border-color:#34343f;}"
)

_STOP_BTN_STYLE = (
    "QPushButton{background:#3a2428; color:#ffd8dc; border:1px solid #7b3c46;"
    "border-radius:8px; padding:6px; font-size:12px; font-weight:700;}"
    "QPushButton:hover{background:#4a2930; border-color:#ff8b8b;}"
)


def _compact_text(text: str, limit: int) -> str:
    value = " ".join((text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)] + "..."


class TaskCard(QWidget):
    """桌面上的一张委托卡。"""

    def __init__(
        self,
        task: dict,
        *,
        on_moved: Optional[Callable[[], None]] = None,
        on_pos_committed: Optional[Callable[[str, QPoint], None]] = None,
        on_start: Optional[Callable[[str], None]] = None,
        on_stop: Optional[Callable[[str], None]] = None,
        on_close: Optional[Callable[["TaskCard"], None]] = None,
        on_edited: Optional[Callable[[str, str, str], None]] = None,
        on_remember: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        super().__init__()
        self.task = dict(task)
        self.task_id = task["id"]
        self._status = task.get("status") or "pending"
        self._linked_count = 0
        self._linked_members: list[dict] = []
        self._result = task.get("result") or ""
        self._drop_active = False
        self._result_expanded = False
        self._on_moved = on_moved
        self._on_pos_committed = on_pos_committed
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_close = on_close
        self._on_edited = on_edited
        self._on_remember = on_remember
        self._drag_offset: QPoint | None = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedWidth(CARD_WIDTH)
        self._build_ui()
        self.set_status(self._status)
        self.set_linked_count(0)
        if self._result:
            self.set_result(self._result)

    # —— UI ——

    def _refresh_frame_style(self) -> None:
        if not hasattr(self, "frame"):
            return
        border = "#f4d06f" if self._drop_active else "#815472"
        bg = "#222033" if self._drop_active else "#1b1a2a"
        self.frame.setStyleSheet(
            f"QWidget#taskCard{{background:{bg}; border:1px solid {border}; border-radius:10px;}}"
            "QWidget{font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI';}"
        )

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(0)

        self.frame = QWidget()
        self.frame.setObjectName("taskCard")
        self._refresh_frame_style()
        body = QVBoxLayout(self.frame)
        body.setContentsMargins(10, 8, 10, 10)
        body.setSpacing(7)

        # 头部：状态 pill + 帮手数 pill + 关闭按钮（头部也是拖拽区）。
        self.header = QWidget()
        self.header.setStyleSheet("background:transparent;")
        self.header.setCursor(Qt.CursorShape.OpenHandCursor)
        head = QHBoxLayout(self.header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)

        self.status_pill = QLabel("")
        head.addWidget(self.status_pill)
        self.linked_pill = QLabel("")
        self.linked_pill.setStyleSheet(
            "color:#cfc6d6; background:#17131f; border:1px solid #3b304a; border-radius:6px;"
            "padding:2px 8px; font-size:10px;"
        )
        head.addWidget(self.linked_pill)
        head.addStretch(1)

        close_btn = QPushButton("×")
        close_btn.setFixedSize(20, 20)
        close_btn.setStyleSheet(
            "QPushButton{background:#271f33; color:#b0a6b8; border:none; border-radius:10px;"
            "font-size:13px; font-weight:bold; padding:0;}"
            "QPushButton:hover{background:#2d1218; color:#ff8b8b;}"
        )
        close_btn.clicked.connect(self._request_close)
        head.addWidget(close_btn)
        body.addWidget(self.header)

        self.title_input = QLineEdit(self.task.get("title") or "")
        self.title_input.setPlaceholderText("委托标题…")
        self.title_input.setStyleSheet(
            "QLineEdit{background:transparent; color:#f7f8fb; border:none;"
            "font-size:13px; font-weight:700; padding:0;}"
            "QLineEdit:disabled{color:#f7f8fb;}"
        )
        self.title_input.editingFinished.connect(self._commit_edit)
        body.addWidget(self.title_input)

        self.desc_input = QPlainTextEdit(self.task.get("desc") or "")
        self.desc_input.setPlaceholderText("委托描述（可选）：目标、边界、期望产出…")
        self.desc_input.setMaximumHeight(72)
        self.desc_input.setStyleSheet(
            "QPlainTextEdit{background:#151923; color:#c6ccdb; border:1px solid #334257;"
            "border-radius:8px; padding:5px 7px; font-size:11.5px;}"
            "QPlainTextEdit:focus{border-color:#d06fa9;}"
            "QScrollBar:vertical{background:transparent;width:6px;}"
            "QScrollBar::handle:vertical{background:#5a5a66;border-radius:3px;}"
        )
        body.addWidget(self.desc_input)

        self.helper_zone = QWidget()
        self.helper_zone.setObjectName("helperZone")
        helper = QVBoxLayout(self.helper_zone)
        helper.setContentsMargins(8, 7, 8, 7)
        helper.setSpacing(5)
        helper_head = QHBoxLayout()
        helper_head.setContentsMargins(0, 0, 0, 0)
        helper_head.setSpacing(6)
        self.helper_title = QLabel("帮手")
        self.helper_title.setStyleSheet("color:#f4d06f; font-size:11px; font-weight:700;")
        self.helper_summary = QLabel("")
        self.helper_summary.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.helper_summary.setStyleSheet("color:#9aa3b8; font-size:10.5px;")
        helper_head.addWidget(self.helper_title)
        helper_head.addStretch(1)
        helper_head.addWidget(self.helper_summary)
        helper.addLayout(helper_head)

        self.helper_chips_host = QWidget()
        self.helper_chips_host.setStyleSheet("background:transparent;")
        self.helper_chips = QHBoxLayout(self.helper_chips_host)
        self.helper_chips.setContentsMargins(0, 0, 0, 0)
        self.helper_chips.setSpacing(4)
        helper.addWidget(self.helper_chips_host)

        self.helper_hint = QLabel("")
        self.helper_hint.setWordWrap(True)
        self.helper_hint.setStyleSheet("color:#737d95; font-size:10.5px;")
        helper.addWidget(self.helper_hint)
        body.addWidget(self.helper_zone)
        self._refresh_helper_zone()

        self.start_btn = QPushButton("开始委托")
        self.start_btn.setStyleSheet(_START_BTN_STYLE)
        self.start_btn.clicked.connect(self._toggle)
        body.addWidget(self.start_btn)

        # 结果区(有结果才显示)
        self.result_header = QWidget()
        self.result_header.setStyleSheet("background:transparent;")
        result_head = QHBoxLayout(self.result_header)
        result_head.setContentsMargins(0, 2, 0, 0)
        result_head.setSpacing(6)
        self.result_title = QLabel("委托结果")
        self.result_title.setStyleSheet("color:#f7f8fb; font-size:11.5px; font-weight:700;")
        self.result_toggle = QPushButton("展开")
        self.result_toggle.setFixedHeight(22)
        self.result_toggle.setStyleSheet(_SMALL_BTN_STYLE)
        self.result_toggle.clicked.connect(self._toggle_result)
        result_head.addWidget(self.result_title)
        result_head.addStretch(1)
        result_head.addWidget(self.result_toggle)
        self.result_header.setVisible(False)
        body.addWidget(self.result_header)

        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        self.result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.result_label.setStyleSheet(
            "background:#151923; color:#f0f0f4; border:1px solid #334257;"
            "border-radius:8px; padding:7px 9px; font-size:11.5px;"
        )
        self.result_label.setMaximumHeight(96)
        self.result_label.setVisible(False)
        body.addWidget(self.result_label)

        self.result_actions = QWidget()
        self.result_actions.setStyleSheet("background:transparent;")
        actions = QHBoxLayout(self.result_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        self.remember_btn = QPushButton("存入记忆")
        self.remember_btn.setStyleSheet(_SMALL_BTN_STYLE)
        self.remember_btn.clicked.connect(self._remember)
        self.copy_btn = QPushButton("复制")
        self.copy_btn.setStyleSheet(_SMALL_BTN_STYLE)
        self.copy_btn.clicked.connect(self._copy)
        self.action_note = QLabel("")
        self.action_note.setStyleSheet("color:#7fe0a8; font-size:10px;")
        actions.addWidget(self.remember_btn)
        actions.addWidget(self.copy_btn)
        actions.addWidget(self.action_note, 1)
        self.result_actions.setVisible(False)
        body.addWidget(self.result_actions)

        outer.addWidget(self.frame)

        # 布局全部建好后再装事件过滤器,避免构建期(layout 尚未就绪)收到事件
        self.header.installEventFilter(self)       # 头部拖拽整窗
        self.desc_input.installEventFilter(self)   # 描述框失焦提交编辑

    # —— 拖拽(头部)+ 描述失焦提交 ——

    def eventFilter(self, watched, event) -> bool:
        if watched is self.header:
            et = event.type()
            if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                return True
            if et == QEvent.Type.MouseMove and self._drag_offset is not None:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                if self._on_moved:
                    self._on_moved()
                return True
            if et == QEvent.Type.MouseButtonRelease:
                self._drag_offset = None
                self._clamp_to_screen()
                if self._on_moved:
                    self._on_moved()
                if self._on_pos_committed:
                    self._on_pos_committed(self.task_id, self.pos())
                return True
        # desc_input 在 _build_ui 后段才创建,而过滤器装在 header 上后立刻会收到
        # 布局事件——用 getattr 防构建期访问未定义属性
        if watched is getattr(self, "desc_input", None) and event.type() == QEvent.Type.FocusOut:
            self._commit_edit()
        return super().eventFilter(watched, event)

    def _clamp_to_screen(self) -> None:
        screen = QGuiApplication.screenAt(self.pos()) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        x = min(max(self.x(), geo.left()), geo.right() - self.width())
        y = min(max(self.y(), geo.top()), geo.bottom() - self.height())
        self.move(x, y)

    # —— 状态与数据 ——

    def anchor_point(self) -> QPoint:
        """头部中心的屏幕坐标（连线终点）。"""
        c = self.header.geometry().center()
        return self.header.parentWidget().mapToGlobal(c) if self.header.parentWidget() else self.mapToGlobal(c)

    def set_drop_target(self, active: bool) -> None:
        """拉线或拖动帮手经过卡片时的视觉反馈。"""
        active = active and self.accepts_helpers()
        if self._drop_active == active:
            return
        self._drop_active = active
        self._refresh_frame_style()
        self._refresh_helper_zone()
        self._fit()

    def accepts_helpers(self) -> bool:
        return self._status == "pending"

    @property
    def status(self) -> str:
        return self._status

    @property
    def linked_count(self) -> int:
        return self._linked_count

    def set_linked_count(self, n: int) -> None:
        self._linked_count = n
        self._linked_members = []
        self._refresh_helper_zone()
        self._refresh_start_enabled()

    def set_linked_members(self, members: list[dict]) -> None:
        self._linked_members = list(members)
        self._linked_count = len(self._linked_members)
        self._refresh_helper_zone()
        self._refresh_start_enabled()

    def set_status(self, status: str) -> None:
        self._status = status
        label, bg, fg, border = _STATUS_TONES.get(status, _STATUS_TONES["pending"])
        self.status_pill.setText(label)
        self.status_pill.setStyleSheet(
            f"background:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:6px; padding:2px 8px; font-size:10px; font-weight:700;"
        )
        editable = status == "pending"
        self.title_input.setReadOnly(not editable)
        self.desc_input.setReadOnly(not editable)
        self._refresh_helper_zone()
        self._refresh_start_enabled()
        self._fit()

    def set_result(self, text: str) -> None:
        self._result = text or ""
        self._result_expanded = False
        self._refresh_result_view()
        self.action_note.clear()
        self._fit()

    def begin_running(self) -> None:
        self.action_note.clear()
        self.set_status("running")

    def finish(self, result: str, status: str = "done") -> None:
        self.set_result(result)
        self.set_status(status)

    def current_title(self) -> str:
        return self.title_input.text().strip()

    def current_desc(self) -> str:
        return self.desc_input.toPlainText().strip()

    def _refresh_helper_zone(self) -> None:
        if not hasattr(self, "helper_zone"):
            return
        active = self._drop_active and self._status == "pending"
        if active:
            bg, border = "#26212b", "#f4d06f"
        elif self._linked_count:
            bg, border = "#191d28", "#4b5870"
        else:
            bg, border = "#17131f", "#3b304a"
        self.helper_zone.setStyleSheet(
            f"QWidget#helperZone{{background:{bg}; border:1px solid {border}; border-radius:8px;}}"
        )

        if self._linked_count <= 0:
            self.linked_pill.setText("未挂载")
            self.linked_pill.setStyleSheet(
                "color:#9aa3b8; background:#17131f; border:1px solid #3b304a; border-radius:6px;"
                "padding:2px 8px; font-size:10px;"
            )
            self.helper_summary.setText("等待")
            hint = "松开到这里即可挂载" if active else "等待帮手挂载"
        else:
            self.linked_pill.setText(f"{self._linked_count} 帮手")
            self.linked_pill.setStyleSheet(
                "color:#f4d06f; background:#211b2a; border:1px solid #6b5662; border-radius:6px;"
                "padding:2px 8px; font-size:10px; font-weight:700;"
            )
            self.helper_summary.setText("协作中" if self._status == "running" else "已挂载")
            if self._status == "running":
                hint = "帮手正在处理，结果会回填到下方"
            elif self._linked_count == 1:
                hint = "单帮手独立处理"
            else:
                hint = "多帮手按不同能力协作"

        self.helper_hint.setText(hint)
        self._refresh_helper_chips()

    def _refresh_helper_chips(self) -> None:
        while self.helper_chips.count():
            item = self.helper_chips.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        if self._linked_members:
            for member in self._linked_members[:3]:
                self._add_helper_chip(
                    member.get("name") or "帮手",
                    member.get("tint") or "#8cb4ff",
                )
            extra = len(self._linked_members) - 3
            if extra > 0:
                self._add_helper_chip(f"+{extra}", "#737d95")
        elif self._linked_count > 0:
            self._add_helper_chip(f"已挂载 {self._linked_count} 个", "#f4d06f")
        else:
            text = "松开挂载" if self._drop_active and self._status == "pending" else "等待帮手"
            self._add_helper_chip(text, "#737d95", muted=True)
        self.helper_chips.addStretch(1)

    def _add_helper_chip(self, text: str, tint: str, *, muted: bool = False) -> None:
        chip = QLabel(_compact_text(text, 12))
        chip.setToolTip(text)
        chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if muted:
            chip.setStyleSheet(
                "background:#23232c; color:#8f98aa; border:1px dashed #4a4d5d;"
                "border-radius:7px; padding:2px 7px; font-size:10.5px;"
            )
        else:
            chip.setStyleSheet(
                f"background:#23232c; color:#f7f8fb; border:1px solid {tint};"
                "border-radius:7px; padding:2px 7px; font-size:10.5px;"
            )
        self.helper_chips.addWidget(chip)

    def _toggle_result(self) -> None:
        self._result_expanded = not self._result_expanded
        self._refresh_result_view()
        self._fit()

    def _refresh_result_view(self) -> None:
        if not hasattr(self, "result_label"):
            return
        text = self._result.strip()
        has = bool(text)
        self.result_header.setVisible(has)
        self.result_label.setVisible(has)
        self.result_actions.setVisible(has)
        if not has:
            self.result_label.clear()
            return

        is_long = len(text) > _RESULT_PREVIEW_LIMIT
        self.result_toggle.setVisible(is_long)
        self.result_toggle.setText("收起" if self._result_expanded else "展开")
        if is_long and not self._result_expanded:
            shown = text[:_RESULT_PREVIEW_LIMIT].rstrip() + "..."
        else:
            shown = text
        self.result_label.setText(shown)
        self.result_label.setMaximumHeight(260 if self._result_expanded else 96)

    def _refresh_start_enabled(self) -> None:
        if self._status == "running":
            self.start_btn.setText("停止委托")
            self.start_btn.setStyleSheet(_STOP_BTN_STYLE)
            self.start_btn.setEnabled(True)  # 作为停止按钮
        elif self._status == "pending" and self._linked_count >= 1:
            self.start_btn.setText("开始委托")
            self.start_btn.setStyleSheet(_START_BTN_STYLE)
            self.start_btn.setEnabled(True)
        elif self._status == "pending":
            self.start_btn.setText("等待帮手")
            self.start_btn.setStyleSheet(_START_BTN_STYLE)
            self.start_btn.setEnabled(False)
        elif self._status == "done":
            self.start_btn.setText("已完成")
            self.start_btn.setStyleSheet(_START_BTN_STYLE)
            self.start_btn.setEnabled(False)
        else:
            self.start_btn.setText("委托出错")
            self.start_btn.setStyleSheet(_START_BTN_STYLE)
            self.start_btn.setEnabled(False)
        if self._status == "pending" and self._linked_count == 0:
            self.start_btn.setToolTip("先把至少 1 个帮手拖到委托卡上")
        else:
            self.start_btn.setToolTip("")

    # —— 交互回调 ——

    def _toggle(self) -> None:
        if self._status == "running":
            if self._on_stop:
                self._on_stop(self.task_id)
        else:
            self._commit_edit()
            if self._on_start:
                self._on_start(self.task_id)

    def _commit_edit(self) -> None:
        if self._status != "pending":
            return
        title, desc = self.current_title(), self.current_desc()
        if title != (self.task.get("title") or "") or desc != (self.task.get("desc") or ""):
            self.task["title"], self.task["desc"] = title, desc
            if self._on_edited:
                self._on_edited(self.task_id, title, desc)

    def _request_close(self) -> None:
        if self._status == "running":
            answer = QMessageBox.question(self, "委托进行中", "委托正在进行，停止并删除这张卡？")
            if answer != QMessageBox.StandardButton.Yes:
                return
        if self._on_close:
            self._on_close(self)

    def _remember(self) -> None:
        if not self._result.strip():
            return
        if self._on_remember:
            self._on_remember(self.task_id, self.current_title(), self._result)
        self.remember_btn.setEnabled(False)
        self.action_note.setText("已存入长期记忆")

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self._result)
        self.action_note.setText("已复制")

    def _fit(self) -> None:
        self.adjustSize()
        if self._on_moved:
            self._on_moved()

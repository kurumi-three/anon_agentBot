"""桌面任务卡(工作模式)。

参考 OpenCove 的空间任务模型:任务和桌宠一样是桌面上的一等实体。用户在卡上写
任务、把桌宠的连接点拖到卡上挂载、点「开始」;结果(单宠执行产出或多宠讨论
总结)落回卡片的结果区,可存入长期记忆。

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

CARD_WIDTH = 280

# 状态 → (中文标签, pill bg, pill fg, pill border)
_STATUS_TONES = {
    "pending": ("待开始", "#252936", "#aeb5c8", "#44495a"),
    "running": ("进行中", "#332b20", "#f4d06f", "#6b5c2b"),
    "done": ("已完成", "#243329", "#7fe0a8", "#2e4938"),
    "error": ("出错", "#3a2428", "#ff6b6b", "#5a3338"),
}

_SMALL_BTN_STYLE = (
    "QPushButton{background:#263448; color:#8cb4ff; border:1px solid #3a4a5f;"
    "border-radius:7px; padding:3px 10px; font-size:10.5px;}"
    "QPushButton:hover{background:#2a3a52;}"
    "QPushButton:disabled{background:#23232c; color:#5a5a66; border-color:#34343f;}"
)


class TaskCard(QWidget):
    """桌面上的一张任务卡。"""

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
        self._result = task.get("result") or ""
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

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(0)

        frame = QWidget()
        frame.setObjectName("taskCard")
        frame.setStyleSheet(
            "QWidget#taskCard{background:#23232c; border:1px solid #3a3a46; border-radius:12px;}"
            "QWidget{font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI';}"
        )
        body = QVBoxLayout(frame)
        body.setContentsMargins(10, 8, 10, 10)
        body.setSpacing(7)

        # 头部:状态 pill + 连接数 pill + ✕(头部也是拖拽区)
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
            "color:#9aa0b2; background:#1c1c24; border-radius:6px;"
            "padding:2px 8px; font-size:10px;"
        )
        head.addWidget(self.linked_pill)
        head.addStretch(1)

        close_btn = QPushButton("×")
        close_btn.setFixedSize(20, 20)
        close_btn.setStyleSheet(
            "QPushButton{background:#2a2f3d; color:#aeb5c8; border:none; border-radius:10px;"
            "font-size:13px; font-weight:bold; padding:0;}"
            "QPushButton:hover{background:#3a3a46; color:#f7f8fb;}"
        )
        close_btn.clicked.connect(self._request_close)
        head.addWidget(close_btn)
        body.addWidget(self.header)

        # 标题
        self.title_input = QLineEdit(self.task.get("title") or "")
        self.title_input.setPlaceholderText("任务标题…")
        self.title_input.setStyleSheet(
            "QLineEdit{background:transparent; color:#f7f8fb; border:none;"
            "font-size:13px; font-weight:700; padding:0;}"
            "QLineEdit:disabled{color:#f7f8fb;}"
        )
        self.title_input.editingFinished.connect(self._commit_edit)
        body.addWidget(self.title_input)

        # 描述
        self.desc_input = QPlainTextEdit(self.task.get("desc") or "")
        self.desc_input.setPlaceholderText("任务描述(可选):目标、边界、期望产出…")
        self.desc_input.setMaximumHeight(72)
        self.desc_input.setStyleSheet(
            "QPlainTextEdit{background:#1c1c24; color:#c6ccdb; border:1px solid #34343f;"
            "border-radius:8px; padding:5px 7px; font-size:11.5px;}"
            "QPlainTextEdit:focus{border-color:#78b4ff;}"
            "QScrollBar:vertical{background:transparent;width:6px;}"
            "QScrollBar::handle:vertical{background:#5a5a66;border-radius:3px;}"
        )
        body.addWidget(self.desc_input)

        # 开始/停止(金色主按钮)
        self.start_btn = QPushButton("开始")
        self.start_btn.setStyleSheet(
            "QPushButton{background:#332b20; color:#f4d06f; border:1px solid #6b5c2b;"
            "border-radius:8px; padding:6px; font-size:12px; font-weight:700;}"
            "QPushButton:hover{background:#413523;}"
            "QPushButton:disabled{background:#23232c; color:#5a5a66; border-color:#34343f;}"
        )
        self.start_btn.clicked.connect(self._toggle)
        body.addWidget(self.start_btn)

        # 结果区(有结果才显示)
        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        self.result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.result_label.setStyleSheet(
            "background:#1c1c24; color:#f0f0f4; border:1px solid #34343f;"
            "border-radius:8px; padding:7px 9px; font-size:11.5px;"
        )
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

        outer.addWidget(frame)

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
        """头部中心的屏幕坐标(连线终点)。"""
        c = self.header.geometry().center()
        return self.header.parentWidget().mapToGlobal(c) if self.header.parentWidget() else self.mapToGlobal(c)

    def set_linked_count(self, n: int) -> None:
        self._linked_count = n
        self.linked_pill.setText(f"已连 {n} 只" if n else "拖桌宠连线到这里")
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
        self.start_btn.setText("停止" if status == "running" else "开始")
        self._refresh_start_enabled()
        self._fit()

    def set_result(self, text: str) -> None:
        self._result = text or ""
        has = bool(self._result.strip())
        self.result_label.setText(self._result)
        self.result_label.setVisible(has)
        self.result_actions.setVisible(has)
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

    def _refresh_start_enabled(self) -> None:
        if self._status == "running":
            self.start_btn.setEnabled(True)  # 作为停止按钮
        else:
            self.start_btn.setEnabled(self._status == "pending" and self._linked_count >= 1)
        if self._status == "pending" and self._linked_count == 0:
            self.start_btn.setToolTip("先把至少 1 只桌宠的连接点拖到卡片上")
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
            answer = QMessageBox.question(self, "任务进行中", "任务正在进行,停止并删除这张卡?")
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

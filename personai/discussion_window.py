"""多 AI 圆桌讨论窗口（独立窗口）。

左侧：成员清单（勾选谁参与本场讨论）+ 管理（添加/编辑/删除成员，每个成员可挂
不同的已配置模型）。右侧：主题输入 + 多色气泡讨论区（每个成员一个色，主持人
旁白细体灰字），底部「开始/停止」。

编排在 discussion.py 的后台线程跑，事件经 Qt 信号转回主线程刷新气泡。

底座对所有成员一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal, QObject, QSize
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from . import delegation as delegation_engine
from . import discussion as discussion_engine
from . import members as members_store
from . import memory
from .member_avatar import MemberAvatar
from .provider_client import load_providers

from .log import get_logger

_log = get_logger("discussion_window")

# 用户能选作形象的文件类型 → avatar.kind 的映射。
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_GIF_EXTS = {".gif"}

# 两种多 AI 范式。
MODE_DISCUSS = "discuss"   # 圆桌讨论：碰观点
MODE_DELEGATE = "delegate"  # 任务委派：分工干活
MEMBER_ITEM_HEIGHT = 78
PROFILE_FAST = "fast"
PROFILE_DEEP = "deep"
DISCUSS_FAST_TURNS = 5
DISCUSS_DEEP_TURNS = 8
DELEGATE_FAST_STEPS = 4
DELEGATE_DEEP_STEPS = 6


class _Signals(QObject):
    moderator = Signal(str)
    speaker_start = Signal(str, str)
    delta = Signal(str, str)
    speaker_done = Signal(str, str)
    summary = Signal(str)
    error = Signal(str)
    timing = Signal(str, float)
    finished = Signal()


class _MemberColumn(QWidget):
    """工作空间里的一列：顶部成员形象 + 名字，下面竖直堆叠该成员的发言。

    分栏布局——每个参与成员一列并排，多 AI 同时推进时一眼看清谁说了什么。
    """

    def __init__(self, member: dict, parent=None) -> None:
        super().__init__(parent)
        self._member = member
        self._tint = member.get("tint") or "#8cb4ff"
        self._cur_bubble: QLabel | None = None
        self._cur_text = ""
        self._status = "等待"
        self.setObjectName("memberColumn")
        self.setFixedWidth(252)
        self.setStyleSheet(
            "QWidget#memberColumn{background:#ffffff; border:1px solid #dde5ef;"
            "border-radius:10px;}"
        )
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        # —— 列头：形象 + 名字 ——
        head = QWidget()
        head.setStyleSheet(
            f"background:#f8fafc; border-radius:9px; border-top:3px solid {self._tint};"
        )
        head_l = QVBoxLayout(head)
        head_l.setContentsMargins(8, 8, 8, 8)
        head_l.setSpacing(4)
        self.avatar = MemberAvatar(self._member, size=64)
        head_l.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignHCenter)
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(6)
        name = QLabel(self._member.get("name", ""))
        name.setStyleSheet("color:#111827; font-weight:600; font-size:12.5px;")
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_badge = QLabel("")
        self.status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name_row.addWidget(name, 1)
        name_row.addWidget(self.status_badge, 0)
        head_l.addLayout(name_row)
        self.time_label = QLabel("")
        self.time_label.setStyleSheet("color:#667085; font-size:10.5px;")
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        head_l.addWidget(self.time_label)
        self.set_status("等待")
        root.addWidget(head)

        # —— 该成员的发言流 ——
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setStyleSheet(
            "QScrollArea{background:transparent; border:none;}"
            "QScrollBar:vertical{background:transparent;width:6px;}"
            "QScrollBar::handle:vertical{background:#c4cdd8;border-radius:3px;}"
        )
        self._msgs_host = QWidget()
        self._msgs_host.setStyleSheet("background:transparent;")
        self._msgs = QVBoxLayout(self._msgs_host)
        self._msgs.setContentsMargins(2, 2, 2, 2)
        self._msgs.setSpacing(6)
        self._msgs.addStretch(1)
        self.scroll.setWidget(self._msgs_host)
        root.addWidget(self.scroll, 1)

    def refresh_avatar(self) -> None:
        self.avatar.set_member(self._member)

    def set_status(self, status: str, detail: str = "") -> None:
        self._status = status
        tones = {
            "等待": ("#f3f5f8", "#667085", "#d8dee8"),
            "发言中": ("#eaf2ff", "#1d4ed8", "#b7cdf8"),
            "完成": ("#eaf8ef", "#167947", "#b9e7ca"),
            "失败": ("#fff0f0", "#c23b3b", "#f0b8b8"),
            "跳过": ("#fff7e6", "#9a6700", "#efd399"),
        }
        bg, fg, border = tones.get(status, tones["等待"])
        self.status_badge.setText(status)
        self.status_badge.setStyleSheet(
            f"background:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:8px; padding:1px 7px; font-size:10px; font-weight:600;"
        )
        self.time_label.setText(detail)

    def start_turn(self) -> QLabel:
        """开一条新发言气泡，返回它以便流式填充。"""
        self.set_status("发言中")
        self._cur_text = ""
        bubble = QLabel("▍")
        bubble.setWordWrap(True)
        bubble.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bubble.setStyleSheet(
            f"background:#f8fafc; color:#182230; padding:8px 10px;"
            f"border-radius:9px; font-size:12.5px; border:1px solid #e1e7ef;"
            f"border-left:3px solid {self._tint};"
        )
        self._msgs.insertWidget(self._msgs.count() - 1, bubble)
        self._cur_bubble = bubble
        self._scroll_bottom()
        return bubble

    def append_delta(self, text: str) -> None:
        if self._cur_bubble is None:
            return
        self._cur_text += text
        self._cur_bubble.setText(self._cur_text + "▍")
        self._scroll_bottom()

    def finish_turn(self, full: str) -> None:
        if self._cur_bubble is not None:
            self._cur_bubble.setText(full or self._cur_text)
        self._cur_bubble = None
        self.set_status("完成", self.time_label.text())

    def _scroll_bottom(self) -> None:
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())


class MemberEditDialog(QDialog):
    """新增/编辑一个讨论成员。"""

    def __init__(self, parent=None, member: dict | None = None) -> None:
        super().__init__(parent)
        self._member = member
        # 表单内的形象草稿（保存前不落盘），默认占位。
        self._avatar = dict((member or {}).get("avatar") or {"kind": "placeholder", "path": ""})
        self._tint = (member or {}).get("tint", "") or "#8cb4ff"
        self.setWindowTitle("编辑成员" if member else "新增成员")
        self.setMinimumWidth(460)
        self._build_ui()
        if member:
            self._load(member)
        self._refresh_avatar_preview()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        root.addWidget(QLabel("名字"))
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("例如：架构师 / 质疑者 / 产品经理")
        self.name_input.textChanged.connect(lambda _t: self._refresh_avatar_preview())
        root.addWidget(self.name_input)

        root.addWidget(QLabel("立场 / 视角（这个成员在讨论里代表什么）"))
        self.persona_input = QPlainTextEdit()
        self.persona_input.setPlaceholderText(
            "例如：你关注长期可维护性与架构清晰度，倾向于反对临时 hack……"
        )
        self.persona_input.setMinimumHeight(110)
        root.addWidget(self.persona_input)

        root.addWidget(QLabel("使用的模型（留空=用默认模型）"))
        self.provider_combo = QComboBox()
        self.provider_combo.addItem("（默认模型）", "")
        for p in load_providers():
            label = f"{p.name} ({p.model})" if p.model else p.name
            self.provider_combo.addItem(label, p.id)
        root.addWidget(self.provider_combo)

        # —— 形象 ——
        root.addWidget(QLabel("形象（用户自定义；留空用染色占位头像）"))
        avatar_row = QHBoxLayout()
        avatar_row.setSpacing(10)
        self.avatar_preview = MemberAvatar(self._preview_member(), size=72)
        avatar_row.addWidget(self.avatar_preview)

        avatar_btns = QVBoxLayout()
        avatar_btns.setSpacing(6)
        self.pick_img_btn = QPushButton("选择图片 / 动图…")
        self.pick_img_btn.clicked.connect(self._pick_image)
        self.pick_sheet_btn = QPushButton("选择动作表（spritesheet）…")
        self.pick_sheet_btn.clicked.connect(self._pick_spritesheet)
        clear_color_row = QHBoxLayout()
        self.color_btn = QPushButton("主题色")
        self.color_btn.clicked.connect(self._pick_color)
        self.clear_avatar_btn = QPushButton("清除形象")
        self.clear_avatar_btn.clicked.connect(self._clear_avatar)
        clear_color_row.addWidget(self.color_btn)
        clear_color_row.addWidget(self.clear_avatar_btn)
        avatar_btns.addWidget(self.pick_img_btn)
        avatar_btns.addWidget(self.pick_sheet_btn)
        avatar_btns.addLayout(clear_color_row)
        avatar_row.addLayout(avatar_btns, 1)
        root.addLayout(avatar_row)

        sheet_grid_row = QHBoxLayout()
        sheet_grid_row.setSpacing(8)
        self.sheet_grid_label = QLabel("动作表网格")
        self.sheet_grid_label.setStyleSheet("color:#888; font-size:11px;")
        self.sheet_cols_spin = QSpinBox()
        self.sheet_cols_spin.setRange(1, 64)
        self.sheet_cols_spin.setValue(8)
        self.sheet_cols_spin.setSuffix(" 列")
        self.sheet_cols_spin.valueChanged.connect(self._on_sheet_grid_changed)
        self.sheet_rows_spin = QSpinBox()
        self.sheet_rows_spin.setRange(1, 64)
        self.sheet_rows_spin.setValue(9)
        self.sheet_rows_spin.setSuffix(" 行")
        self.sheet_rows_spin.valueChanged.connect(self._on_sheet_grid_changed)
        sheet_grid_row.addWidget(self.sheet_grid_label)
        sheet_grid_row.addWidget(self.sheet_cols_spin)
        sheet_grid_row.addWidget(self.sheet_rows_spin)
        sheet_grid_row.addStretch(1)
        root.addLayout(sheet_grid_row)

        self.avatar_hint = QLabel("")
        self.avatar_hint.setStyleSheet("color:#888; font-size:11px;")
        self.avatar_hint.setWordWrap(True)
        root.addWidget(self.avatar_hint)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("保存")
        ok.clicked.connect(self._on_ok)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        root.addLayout(btns)

    def _preview_member(self) -> dict:
        return {
            "name": self.name_input.text() if hasattr(self, "name_input") else "",
            "tint": self._tint,
            "avatar": self._avatar,
        }

    def _refresh_avatar_preview(self) -> None:
        self.avatar_preview.set_member(self._preview_member())
        kind = self._avatar.get("kind", "placeholder")
        path = self._avatar.get("path", "")
        label_map = {
            "placeholder": "当前：染色占位头像",
            "image": "当前：静态图片",
            "gif": "当前：GIF 动图",
            "spritesheet": "当前：动作表（首行循环）",
        }
        tip = label_map.get(kind, "")
        if path:
            tip += f"\n{Path(path).name}"
        if hasattr(self, "sheet_cols_spin"):
            is_sheet = kind == "spritesheet"
            grid = self._avatar.get("grid") if isinstance(self._avatar.get("grid"), dict) else {}
            cols = self._sheet_dimension(grid.get("columns"), 8)
            rows = self._sheet_dimension(grid.get("rows"), 9)
            self.sheet_cols_spin.blockSignals(True)
            self.sheet_rows_spin.blockSignals(True)
            self.sheet_cols_spin.setValue(cols)
            self.sheet_rows_spin.setValue(rows)
            self.sheet_cols_spin.blockSignals(False)
            self.sheet_rows_spin.blockSignals(False)
            self.sheet_grid_label.setEnabled(is_sheet)
            self.sheet_cols_spin.setEnabled(is_sheet)
            self.sheet_rows_spin.setEnabled(is_sheet)
            if is_sheet:
                tip += f"\n网格：{cols} 列 × {rows} 行"
        self.avatar_hint.setText(tip)

    def _sheet_dimension(self, value, default: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(1, min(64, parsed))

    def _current_sheet_grid(self) -> dict:
        return {
            "columns": self.sheet_cols_spin.value(),
            "rows": self.sheet_rows_spin.value(),
        }

    def _on_sheet_grid_changed(self, *_args) -> None:
        if self._avatar.get("kind") != "spritesheet":
            return
        self._avatar["grid"] = self._current_sheet_grid()
        self._refresh_avatar_preview()

    def _pick_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择形象图片 / 动图", "",
            "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif)",
        )
        if not path:
            return
        ext = Path(path).suffix.lower()
        kind = "gif" if ext in _GIF_EXTS else "image"
        self._avatar = {"kind": kind, "path": path}
        self._refresh_avatar_preview()

    def _pick_spritesheet(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择动作表 spritesheet", "",
            "图片 (*.png *.webp *.jpg *.jpeg)",
        )
        if not path:
            return
        # 默认按 8×9（与桌宠同款）解析；用户给同布局表即可动。
        self._avatar = {"kind": "spritesheet", "path": path, "grid": self._current_sheet_grid()}
        self._refresh_avatar_preview()

    def _pick_color(self) -> None:
        color = QColorDialog.getColor(QColor(self._tint), self, "选择主题色")
        if color.isValid():
            self._tint = color.name()
            self._refresh_avatar_preview()

    def _clear_avatar(self) -> None:
        self._avatar = {"kind": "placeholder", "path": ""}
        self._refresh_avatar_preview()

    def _load(self, member: dict) -> None:
        self.name_input.setText(member.get("name", ""))
        self.persona_input.setPlainText(member.get("persona", ""))
        idx = self.provider_combo.findData(member.get("providerId", ""))
        self.provider_combo.setCurrentIndex(max(idx, 0))

    def _on_ok(self) -> None:
        name = self.name_input.text().strip()
        if not name:
            QMessageBox.warning(self, "缺少信息", "请填写成员名字。")
            return
        persona = self.persona_input.toPlainText().strip()
        provider_id = self.provider_combo.currentData() or ""
        try:
            if self._member:
                members_store.update_member(
                    self._member["id"], name=name, persona=persona,
                    provider_id=provider_id, tint=self._tint, avatar=self._avatar,
                )
            else:
                members_store.add_member(
                    name, persona, provider_id, tint=self._tint, avatar=self._avatar,
                )
        except ValueError as e:
            QMessageBox.warning(self, "无法保存", str(e))
            return
        self.accept()


class DiscussionWindow(QDialog):
    """多 AI 圆桌讨论主窗口。"""

    def __init__(self, parent=None, mode: str = "work") -> None:
        super().__init__(parent)
        self._mode = mode
        self._members: list[dict] = []
        self._columns: dict[str, _MemberColumn] = {}
        self._discussion = None  # Discussion | Delegation，两者都有 cancel()
        self._running = False
        self._cur_topic = ""  # 本场主题/任务，结论回流记忆时当 question
        self._turn_count = 0
        self._last_total_timing = ""
        self._latest_summary = ""
        self._stage = "prepare"

        self._signals = _Signals()
        self._signals.moderator.connect(self._on_moderator)
        self._signals.speaker_start.connect(self._on_speaker_start)
        self._signals.delta.connect(self._on_delta)
        self._signals.speaker_done.connect(self._on_speaker_done)
        self._signals.summary.connect(self._on_summary)
        self._signals.error.connect(self._on_error)
        self._signals.timing.connect(self._on_timing)
        self._signals.finished.connect(self._on_finished)

        self.setWindowTitle("圆桌讨论")
        self.setMinimumSize(900, 600)
        self._build_ui()
        self._reload_members()

    # —— UI ——

    def _build_ui(self) -> None:
        self.setObjectName("discussionWindow")
        self.setStyleSheet(
            "QWidget#discussionWindow{background:#f4f6fa;}"
            "QWidget{font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI';}"
            "QPushButton{background:#ffffff; color:#344054; border:1px solid #d0d7e2;"
            "border-radius:7px; padding:6px 11px; font-size:12px;}"
            "QPushButton:hover{background:#f8fafc; border-color:#b8c2cf;}"
            "QPushButton:pressed{background:#eef2f7;}"
            "QPushButton:disabled{background:#eef1f5; color:#98a2b3; border-color:#dbe1e8;}"
            "QComboBox{background:#ffffff; color:#1f2937; border:1px solid #d0d7e2;"
            "border-radius:7px; padding:5px 9px; font-size:12px;}"
            "QComboBox:focus{border-color:#5b8def;}"
            "QComboBox:disabled{background:#eef1f5; color:#98a2b3;}"
            "QToolTip{background:#111827; color:#ffffff; border:none; padding:5px 7px;}"
        )
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setStyleSheet("QSplitter::handle{background:transparent; width:8px;}")
        root.addWidget(splitter)

        # 左：成员管理
        left_host = QWidget()
        left_host.setObjectName("leftPanel")
        left_host.setStyleSheet(
            "QWidget#leftPanel{background:#ffffff; border:1px solid #dde5ef; border-radius:12px;}"
        )
        left = QVBoxLayout(left_host)
        left.setContentsMargins(12, 12, 12, 12)
        left.setSpacing(9)
        title = QLabel("讨论成员")
        title.setStyleSheet("color:#111827; font-weight:700; font-size:14px;")
        left.addWidget(title)
        hint = QLabel("勾选参与本场讨论的成员（至少 2 个）。")
        hint.setStyleSheet("color:#667085; font-size:11px;")
        hint.setWordWrap(True)
        left.addWidget(hint)

        self.member_state = QLabel("")
        self.member_state.setWordWrap(True)
        self.member_state.setStyleSheet("color:#667085; font-size:11px;")
        left.addWidget(self.member_state)

        self.member_list = QListWidget()
        self.member_list.itemDoubleClicked.connect(lambda _i: self._edit_member())
        self.member_list.itemChanged.connect(lambda _i: self._update_member_status())
        self.member_list.setStyleSheet(
            "QListWidget{background:#f8fafc; color:#1f2937; border:1px solid #e1e7ef;"
            "border-radius:9px; outline:none; padding:3px;}"
            "QListWidget::item{border-bottom:1px solid #e8edf3; border-radius:7px; margin:1px;}"
            "QListWidget::item:hover{background:#eef4ff;}"
            "QListWidget::item:selected{background:#eaf2ff; color:#111827;}"
            "QScrollBar:vertical{background:transparent;width:6px;}"
            "QScrollBar::handle:vertical{background:#c4cdd8;border-radius:3px;}"
        )
        left.addWidget(self.member_list, 1)

        select_row = QHBoxLayout()
        select_all_btn = QPushButton("全选")
        select_all_btn.clicked.connect(lambda: self._set_all_members_checked(True))
        select_none_btn = QPushButton("清空选择")
        select_none_btn.clicked.connect(lambda: self._set_all_members_checked(False))
        select_row.addWidget(select_all_btn)
        select_row.addWidget(select_none_btn)
        left.addLayout(select_row)

        mbtns = QHBoxLayout()
        add_btn = QPushButton("添加")
        add_btn.clicked.connect(self._add_member)
        edit_btn = QPushButton("编辑")
        edit_btn.clicked.connect(self._edit_member)
        del_btn = QPushButton("删除")
        del_btn.clicked.connect(self._remove_member)
        mbtns.addWidget(add_btn)
        mbtns.addWidget(edit_btn)
        mbtns.addWidget(del_btn)
        left.addLayout(mbtns)

        # 主持人模型（圆桌讨论里负责调度+总结的那个 AI 用哪个模型）
        self.moderator_label = QLabel("主持人模型（圆桌讨论调度+总结）")
        self.moderator_label.setStyleSheet("color:#667085; font-size:11px; margin-top:6px;")
        left.addWidget(self.moderator_label)
        self.moderator_combo = QComboBox()
        self.moderator_combo.addItem("（默认模型）", "")
        for p in load_providers():
            lbl = f"{p.name} ({p.model})" if p.model else p.name
            self.moderator_combo.addItem(lbl, p.id)
        saved = discussion_engine.get_moderator_provider_id()
        idx = self.moderator_combo.findData(saved)
        self.moderator_combo.setCurrentIndex(max(idx, 0))
        self.moderator_combo.currentIndexChanged.connect(self._on_moderator_changed)
        left.addWidget(self.moderator_combo)

        left_host.setMinimumWidth(284)
        left_host.setMaximumWidth(312)
        splitter.addWidget(left_host)

        # 右：讨论区
        right_host = QWidget()
        right_host.setObjectName("discussionWorkspace")
        right_host.setStyleSheet("QWidget#discussionWorkspace{background:transparent;}")
        right = QVBoxLayout(right_host)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(9)

        # 范式切换：圆桌讨论（碰观点）/ 任务委派（分工干活）
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.discuss_mode_btn = QPushButton("圆桌讨论")
        self.delegate_mode_btn = QPushButton("任务委派")
        for btn, mode in ((self.discuss_mode_btn, MODE_DISCUSS), (self.delegate_mode_btn, MODE_DELEGATE)):
            btn.setCheckable(True)
            btn.setProperty("mode", mode)
            btn.setStyleSheet(
                "QPushButton{background:#ffffff; color:#475467; border:1px solid #d0d7e2;"
                "border-radius:8px; padding:6px 14px; font-size:12px; font-weight:600;}"
                "QPushButton:hover{background:#f8fafc; border-color:#b8c2cf;}"
                "QPushButton:checked{background:#2563eb; color:#ffffff; border-color:#2563eb;}"
                "QPushButton:disabled{color:#98a2b3; background:#eef1f5; border-color:#dbe1e8;}"
            )
            self.mode_group.addButton(btn)
            btn.clicked.connect(self._on_paradigm_changed)
        self.discuss_mode_btn.setChecked(True)
        topic_row = QHBoxLayout()
        topic_row.addWidget(self.discuss_mode_btn)
        topic_row.addWidget(self.delegate_mode_btn)
        self.topic_input = QLineEdit()
        self.topic_input.returnPressed.connect(self._start)
        self.topic_input.textChanged.connect(lambda _t: self._update_start_state())
        self.topic_input.setStyleSheet(
            "QLineEdit{background:#ffffff; color:#111827; border:1px solid #d0d7e2;"
            "border-radius:8px; padding:7px 10px; font-size:13px;}"
            "QLineEdit:focus{border-color:#2563eb;}"
            "QLineEdit:disabled{background:#eef1f5; color:#98a2b3;}"
        )
        topic_row.addWidget(self.topic_input, 1)
        self.start_btn = QPushButton("开始")
        self.start_btn.setStyleSheet(
            "QPushButton{background:#2563eb; color:#ffffff; border:1px solid #2563eb;"
            "border-radius:8px; padding:7px 16px; font-size:12.5px; font-weight:700;}"
            "QPushButton:hover{background:#1d4ed8; border-color:#1d4ed8;}"
            "QPushButton:pressed{background:#1e40af; border-color:#1e40af;}"
            "QPushButton:disabled{background:#c8d3e3; color:#ffffff; border-color:#c8d3e3;}"
        )
        self.start_btn.clicked.connect(self._toggle)
        topic_row.addWidget(self.start_btn)
        right.addLayout(topic_row)

        option_row = QHBoxLayout()
        option_row.setSpacing(8)
        self.profile_group = QButtonGroup(self)
        self.profile_group.setExclusive(True)
        self.fast_profile_btn = QPushButton("快速")
        self.deep_profile_btn = QPushButton("深度")
        for btn, profile in ((self.fast_profile_btn, PROFILE_FAST), (self.deep_profile_btn, PROFILE_DEEP)):
            btn.setCheckable(True)
            btn.setProperty("profile", profile)
            btn.setStyleSheet(
                "QPushButton{background:#ffffff; color:#475467; border:1px solid #d0d7e2;"
                "border-radius:7px; padding:4px 12px; font-size:11.5px; font-weight:600;}"
                "QPushButton:hover{background:#f8fafc; border-color:#b8c2cf;}"
                "QPushButton:checked{background:#eaf2ff; color:#1d4ed8; border-color:#9dbbf8;}"
                "QPushButton:disabled{color:#98a2b3; background:#eef1f5; border-color:#dbe1e8;}"
            )
            self.profile_group.addButton(btn)
            btn.clicked.connect(self._on_profile_changed)
            option_row.addWidget(btn)
        self.fast_profile_btn.setChecked(True)
        self.estimate_label = QLabel("")
        self.estimate_label.setStyleSheet("color:#667085; font-size:11px;")
        self.estimate_label.setWordWrap(True)
        option_row.addWidget(self.estimate_label, 1)
        right.addLayout(option_row)

        stage_row = QHBoxLayout()
        stage_row.setSpacing(6)
        self.stage_chips: dict[str, QLabel] = {}
        for key, label in (
            ("prepare", "准备"),
            ("running", "运行"),
            ("summary", "总结"),
            ("done", "结束"),
        ):
            chip = QLabel(label)
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            stage_row.addWidget(chip)
            self.stage_chips[key] = chip
        self.stage_detail = QLabel("")
        self.stage_detail.setStyleSheet("color:#667085; font-size:11px; padding-left:6px;")
        self.stage_detail.setWordWrap(True)
        stage_row.addWidget(self.stage_detail, 1)
        right.addLayout(stage_row)
        self._set_stage("prepare", "等待输入主题和成员")
        self._on_paradigm_changed()  # 初始化占位文案/按钮

        # —— 工作空间：成员分栏区（每人一列，横向并排）——
        self.cols_scroll = QScrollArea()
        self.cols_scroll.setWidgetResizable(True)
        self.cols_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.cols_scroll.setStyleSheet(
            "QScrollArea{background:#ffffff;border-radius:12px;border:1px solid #dde5ef;}"
            "QScrollBar:horizontal{background:transparent;height:7px;}"
            "QScrollBar::handle:horizontal{background:#c4cdd8;border-radius:3px;}"
        )
        self.cols_host = QWidget()
        self.cols_host.setStyleSheet("background:transparent;")
        self.cols_layout = QHBoxLayout(self.cols_host)
        self.cols_layout.setContentsMargins(12, 12, 12, 12)
        self.cols_layout.setSpacing(10)
        self.cols_layout.addStretch(1)
        self.cols_scroll.setWidget(self.cols_host)
        right.addWidget(self.cols_scroll, 3)

        # 空状态（没开始时显示）
        self.empty_state = QWidget()
        self.empty_state.setStyleSheet(
            "background:transparent; border:none;"
        )
        empty_l = QVBoxLayout(self.empty_state)
        empty_l.setContentsMargins(22, 18, 22, 18)
        empty_l.setSpacing(8)
        self.empty_title = QLabel("等待开始")
        self.empty_title.setStyleSheet("color:#111827; font-size:18px; font-weight:700;")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_meta = QLabel("")
        self.empty_meta.setStyleSheet("color:#667085; font-size:12px;")
        self.empty_meta.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_meta.setWordWrap(True)
        empty_l.addStretch(1)
        empty_l.addWidget(self.empty_title)
        empty_l.addWidget(self.empty_meta)
        empty_l.addStretch(1)
        self.cols_layout.insertWidget(0, self.empty_state, 10)

        self.report_card = QWidget()
        self.report_card.setObjectName("finalReportCard")
        self.report_card.setVisible(False)
        self.report_card.setStyleSheet(
            "QWidget#finalReportCard{background:#ffffff; border:1px solid #c7d7fe;"
            "border-radius:12px;}"
        )
        report_l = QVBoxLayout(self.report_card)
        report_l.setContentsMargins(12, 10, 12, 10)
        report_l.setSpacing(8)
        report_head = QHBoxLayout()
        report_title = QLabel("最终报告")
        report_title.setStyleSheet("color:#111827; font-size:13px; font-weight:700;")
        self.report_meta = QLabel("")
        self.report_meta.setStyleSheet("color:#667085; font-size:11px;")
        report_head.addWidget(report_title)
        report_head.addWidget(self.report_meta, 1)
        report_l.addLayout(report_head)
        self.report_body = QPlainTextEdit()
        self.report_body.setReadOnly(True)
        self.report_body.setMaximumHeight(150)
        self.report_body.setStyleSheet(
            "QPlainTextEdit{background:#f8fafc; color:#182230; border:1px solid #e1e7ef;"
            "border-radius:8px; padding:7px 9px; font-size:12.5px;}"
            "QScrollBar:vertical{background:transparent;width:6px;}"
            "QScrollBar::handle:vertical{background:#c4cdd8;border-radius:3px;}"
        )
        report_l.addWidget(self.report_body)
        report_actions = QHBoxLayout()
        report_actions.setSpacing(8)
        self.save_report_btn = QPushButton("存入长期记忆")
        self.save_report_btn.clicked.connect(self._save_report_to_memory)
        self.copy_report_btn = QPushButton("复制")
        self.copy_report_btn.clicked.connect(self._copy_report)
        for btn in (self.save_report_btn, self.copy_report_btn):
            btn.setStyleSheet(
                "QPushButton{background:#eaf2ff; color:#1d4ed8; border:1px solid #c7d7fe;"
                "border-radius:8px; padding:5px 12px; font-size:11.5px;}"
                "QPushButton:hover{background:#dbeafe;}"
                "QPushButton:disabled{color:#98a2b3; background:#eef1f5; border-color:#dbe1e8;}"
            )
        self.report_note = QLabel("")
        self.report_note.setStyleSheet("color:#167947; font-size:11px;")
        report_actions.addWidget(self.save_report_btn)
        report_actions.addWidget(self.copy_report_btn)
        report_actions.addWidget(self.report_note, 1)
        report_l.addLayout(report_actions)
        right.addWidget(self.report_card, 0)

        # —— 主持人旁白 + 最终总结条（在分栏区下方）——
        self.bottom_scroll = QScrollArea()
        self.bottom_scroll.setWidgetResizable(True)
        self.bottom_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.bottom_scroll.setMaximumHeight(88)
        self.bottom_scroll.setStyleSheet(
            "QScrollArea{background:#ffffff;border:1px solid #dde5ef;border-radius:10px;}"
            "QScrollBar:vertical{background:transparent;width:6px;}"
            "QScrollBar::handle:vertical{background:#c4cdd8;border-radius:3px;}"
        )
        self.bottom_host = QWidget()
        self.bottom_host.setStyleSheet("background:transparent;")
        self.bottom_layout = QVBoxLayout(self.bottom_host)
        self.bottom_layout.setContentsMargins(10, 6, 10, 6)
        self.bottom_layout.setSpacing(4)
        self.bottom_layout.addStretch(1)
        self.bottom_scroll.setWidget(self.bottom_host)
        right.addWidget(self.bottom_scroll, 1)

        self.status = QLabel("")
        self.status.setStyleSheet("color:#667085; font-size:11px;")
        right.addWidget(self.status)

        splitter.addWidget(right_host)
        splitter.setStretchFactor(1, 1)

    # —— 成员管理 ——

    def _reload_members(self) -> None:
        checked_ids = self._checked_ids()
        self._members = members_store.list_members()
        self.member_list.clear()
        for m in self._members:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, m["id"])
            item.setToolTip((m.get("persona") or "未填写立场 / 视角").strip())
            item.setSizeHint(QSize(0, MEMBER_ITEM_HEIGHT))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            # 首次默认全勾；重载时保留之前的勾选。
            if not checked_ids or m["id"] in checked_ids:
                item.setCheckState(Qt.CheckState.Checked)
            else:
                item.setCheckState(Qt.CheckState.Unchecked)
            self.member_list.addItem(item)
            self.member_list.setItemWidget(item, self._member_list_widget(m))
        self._update_member_status()

    def _provider_label(self, provider_id: str) -> str:
        if not provider_id:
            return "默认模型"
        for p in load_providers():
            if p.id == provider_id:
                return f"模型：{p.name}"
        return "默认模型"

    def _member_list_widget(self, member: dict) -> QWidget:
        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.setStyleSheet("background:transparent;")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 7, 8, 7)
        layout.setSpacing(8)

        layout.addWidget(MemberAvatar(member, size=42))

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(3)
        name = QLabel(member.get("name", ""))
        name.setStyleSheet(
            "color:#111827; font-size:12.5px; font-weight:700;"
        )
        provider = QLabel(self._provider_label(member.get("providerId", "")))
        provider.setStyleSheet("color:#667085; font-size:11px;")
        text_col.addWidget(name)
        text_col.addWidget(provider)
        layout.addLayout(text_col, 1)

        tint = QLabel("")
        color = member.get("tint") or "#8cb4ff"
        tint.setFixedSize(10, 34)
        tint.setStyleSheet(f"background:{color}; border-radius:5px;")
        layout.addWidget(tint)
        return row

    def _checked_ids(self) -> set[str]:
        ids = set()
        for i in range(self.member_list.count()):
            item = self.member_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                ids.add(item.data(Qt.ItemDataRole.UserRole))
        return ids

    def _set_all_members_checked(self, checked: bool) -> None:
        self.member_list.blockSignals(True)
        try:
            state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            for i in range(self.member_list.count()):
                self.member_list.item(i).setCheckState(state)
        finally:
            self.member_list.blockSignals(False)
        self._update_member_status()

    def _update_member_status(self) -> None:
        if not hasattr(self, "member_state"):
            return
        total = self.member_list.count()
        selected = len(self._checked_ids())
        min_n = 1 if self._paradigm() == MODE_DELEGATE else 2
        ready = selected >= min_n
        mode_label = "任务委派" if self._paradigm() == MODE_DELEGATE else "圆桌讨论"
        if total <= 0:
            self.member_state.setText("还没有成员。先添加至少 1 个成员。")
            self.member_state.setStyleSheet("color:#c23b3b; font-size:11px;")
        else:
            self.member_state.setText(f"已选 {selected} / 共 {total}，{mode_label}至少需要 {min_n} 个成员。")
            self.member_state.setStyleSheet(
                "color:#167947; font-size:11px;" if ready else "color:#9a6700; font-size:11px;"
            )
        self._refresh_empty_state()
        self._refresh_estimate()
        self._update_start_state()

    def _has_topic(self) -> bool:
        return bool(self.topic_input.text().strip()) if hasattr(self, "topic_input") else False

    def _has_enough_members(self) -> bool:
        min_n = 1 if self._paradigm() == MODE_DELEGATE else 2
        return len(self._checked_ids()) >= min_n

    def _update_start_state(self) -> None:
        if not hasattr(self, "start_btn"):
            return
        if self._running:
            self.start_btn.setEnabled(True)
            self.start_btn.setToolTip("")
            return
        has_topic = self._has_topic()
        has_members = self._has_enough_members()
        self.start_btn.setEnabled(has_topic and has_members)
        if not has_topic:
            self.start_btn.setToolTip("先输入内容")
        elif not has_members:
            self.start_btn.setToolTip("成员数量不足")
        else:
            self.start_btn.setToolTip("")
        self._refresh_empty_state()

    def _refresh_empty_state(self) -> None:
        if not hasattr(self, "empty_meta"):
            return
        selected = len(self._checked_ids())
        mode_label = "任务委派" if self._paradigm() == MODE_DELEGATE else "圆桌讨论"
        profile_label = "深度" if self._profile() == PROFILE_DEEP else "快速"
        topic = self.topic_input.text().strip() if hasattr(self, "topic_input") else ""
        self.empty_title.setText("等待委派" if self._paradigm() == MODE_DELEGATE else "等待讨论")
        topic_text = topic if topic else "未输入内容"
        self.empty_meta.setText(f"{mode_label} · {profile_label}模式 · 已选 {selected} 个成员 · {topic_text}")

    def _set_stage(self, stage: str, detail: str = "") -> None:
        self._stage = stage
        for key, chip in getattr(self, "stage_chips", {}).items():
            active = key == stage
            chip.setStyleSheet(
                "background:#2563eb; color:#ffffff; border:1px solid #2563eb;"
                "border-radius:8px; padding:4px 10px; font-size:11px; font-weight:700;"
                if active
                else "background:#ffffff; color:#667085; border:1px solid #d0d7e2;"
                "border-radius:8px; padding:4px 10px; font-size:11px;"
            )
        if hasattr(self, "stage_detail"):
            self.stage_detail.setText(detail)

    def _selected_member(self) -> dict | None:
        item = self.member_list.currentItem()
        if not item:
            return None
        mid = item.data(Qt.ItemDataRole.UserRole)
        return next((m for m in self._members if m["id"] == mid), None)

    def _add_member(self) -> None:
        if MemberEditDialog(self).exec():
            self._reload_members()

    def _edit_member(self) -> None:
        member = self._selected_member()
        if not member:
            QMessageBox.information(self, "选择成员", "先在列表里选中一个成员。")
            return
        if MemberEditDialog(self, member).exec():
            self._reload_members()

    def _remove_member(self) -> None:
        member = self._selected_member()
        if not member:
            return
        if QMessageBox.question(
            self, "删除成员", f"删除成员「{member['name']}」？"
        ) != QMessageBox.StandardButton.Yes:
            return
        members_store.remove_member(member["id"])
        self._reload_members()

    # —— 讨论流程 ——

    def _paradigm(self) -> str:
        return MODE_DELEGATE if self.delegate_mode_btn.isChecked() else MODE_DISCUSS

    def _profile(self) -> str:
        return PROFILE_DEEP if self.deep_profile_btn.isChecked() else PROFILE_FAST

    def _discussion_turns(self) -> int:
        return DISCUSS_DEEP_TURNS if self._profile() == PROFILE_DEEP else DISCUSS_FAST_TURNS

    def _delegation_steps(self) -> int:
        return DELEGATE_DEEP_STEPS if self._profile() == PROFILE_DEEP else DELEGATE_FAST_STEPS

    def _estimated_call_range(self) -> tuple[int, int]:
        selected = len(self._checked_ids())
        if self._paradigm() == MODE_DELEGATE:
            steps = self._delegation_steps()
            low = 1 + min(steps, max(1, selected)) + 1
            high = 1 + steps + 1
            return low, high
        warmup_turns = min(self._discussion_turns(), max(1, selected))
        extra_turns = max(0, self._discussion_turns() - selected)
        low = warmup_turns + (1 if extra_turns else 0) + 1
        high = self._discussion_turns() + extra_turns + 1
        return low, high

    def _refresh_estimate(self) -> None:
        if not hasattr(self, "estimate_label"):
            return
        selected = len(self._checked_ids())
        profile = "深度" if self._profile() == PROFILE_DEEP else "快速"
        if self._paradigm() == MODE_DELEGATE:
            detail = f"最多 {self._delegation_steps()} 个子任务"
        else:
            detail = f"最多 {self._discussion_turns()} 轮发言"
        low, high = self._estimated_call_range()
        calls = f"{low} 次" if low == high else f"{low}-{high} 次"
        self.estimate_label.setText(
            f"{profile}模式 · 已选 {selected} 个成员 · {detail} · 预计约 {calls}模型调用"
        )

    def _on_profile_changed(self, *_args) -> None:
        if self._running:
            return
        self._refresh_estimate()
        self._refresh_empty_state()

    def _on_paradigm_changed(self, *_args) -> None:
        if self._running:
            return
        if self._paradigm() == MODE_DELEGATE:
            self.topic_input.setPlaceholderText(
                "派一个任务让大家分工完成，例如：帮我设计并写出这个登录模块"
            )
        else:
            self.topic_input.setPlaceholderText(
                "抛一个主题让大家讨论，例如：要不要现在重构这块代码？"
            )
        self.moderator_label.setEnabled(self._paradigm() == MODE_DISCUSS)
        self.moderator_combo.setEnabled(self._paradigm() == MODE_DISCUSS)
        self.start_btn.setText("开始委派" if self._paradigm() == MODE_DELEGATE else "开始讨论")
        self._update_member_status()
        self._refresh_estimate()

    def _toggle(self) -> None:
        if self._running:
            self._stop()
        else:
            self._start()

    def _start(self) -> None:
        if self._running:
            return
        is_delegate = self._paradigm() == MODE_DELEGATE
        topic = self.topic_input.text().strip()
        if not topic:
            QMessageBox.information(
                self, "缺少内容", "先输入一个任务。" if is_delegate else "先输入一个讨论主题。"
            )
            return
        checked = self._checked_ids()
        participants = [m for m in self._members if m["id"] in checked]
        min_n = 1 if is_delegate else 2  # 委派至少 1 人即可分活；讨论至少 2 人才有交锋
        if len(participants) < min_n:
            QMessageBox.information(
                self, "成员不足",
                f"至少勾选 {min_n} 个成员。",
            )
            return

        self._cur_topic = topic
        self._turn_count = 0
        self._last_total_timing = ""
        self._latest_summary = ""
        self.report_card.setVisible(False)
        self.report_body.clear()
        self.report_meta.clear()
        self.report_note.clear()
        self.save_report_btn.setEnabled(True)
        self._build_columns(participants)
        self._clear_bottom()
        self._add_bottom_line(("任务：" if is_delegate else "主题：") + topic)
        self._set_running(True)
        self._set_stage("running", "等待第一位成员发言")

        events = discussion_engine.DiscussionEvents(
            on_moderator=self._signals.moderator.emit,
            on_speaker_start=self._signals.speaker_start.emit,
            on_delta=self._signals.delta.emit,
            on_speaker_done=self._signals.speaker_done.emit,
            on_summary=self._signals.summary.emit,
            on_error=self._signals.error.emit,
            on_timing=self._signals.timing.emit,
            on_finished=self._signals.finished.emit,
        )
        if is_delegate:
            self._discussion = delegation_engine.run_delegation(
                topic,
                participants,
                events,
                max_steps=self._delegation_steps(),
                mode=self._mode,
            )
        else:
            self._discussion = discussion_engine.run_discussion(
                topic,
                participants,
                events,
                max_turns=self._discussion_turns(),
                mode=self._mode,
                moderator_provider_id=self.moderator_combo.currentData() or "",
            )

    def _stop(self) -> None:
        if self._discussion:
            self._discussion.cancel()
        self.status.setText("正在停止…")

    def _on_moderator_changed(self, *_args) -> None:
        """主持人模型选择改变即保存（圆桌讨论下次就用它）。"""
        try:
            discussion_engine.set_moderator_provider_id(self.moderator_combo.currentData() or "")
        except Exception as e:  # noqa: BLE001
            _log.warning(f"保存主持人模型失败: {e}")

    def _set_running(self, running: bool) -> None:
        self._running = running
        if running:
            self.start_btn.setText("停止")
        else:
            self.start_btn.setText("开始委派" if self._paradigm() == MODE_DELEGATE else "开始讨论")
        self.topic_input.setEnabled(not running)
        self.member_list.setEnabled(not running)
        self.discuss_mode_btn.setEnabled(not running)
        self.delegate_mode_btn.setEnabled(not running)
        self.fast_profile_btn.setEnabled(not running)
        self.deep_profile_btn.setEnabled(not running)
        self.moderator_combo.setEnabled(not running and self._paradigm() == MODE_DISCUSS)
        self.status.setText("进行中 · 等待发言" if running else "")
        self._update_member_status()

    # —— 分栏工作空间渲染 ——

    def _build_columns(self, participants: list[dict]) -> None:
        """按参与成员建好每人一列。"""
        self._clear_columns()
        self.empty_state.setVisible(False)
        self._columns = {}
        for p in participants:
            col = _MemberColumn(p)
            # 插在末尾 stretch 之前，保持左对齐。
            self.cols_layout.insertWidget(self.cols_layout.count() - 1, col)
            self._columns[p["id"]] = col

    def _clear_columns(self) -> None:
        for i in reversed(range(self.cols_layout.count())):
            w = self.cols_layout.itemAt(i).widget()
            if isinstance(w, _MemberColumn):
                w.deleteLater()
                self.cols_layout.takeAt(i)
        self._columns = {}
        if hasattr(self, "empty_state"):
            self.empty_state.setVisible(True)
            self._refresh_empty_state()

    def _clear_bottom(self) -> None:
        while self.bottom_layout.count() > 1:
            item = self.bottom_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

    def _add_bottom_line(self, text: str, *, summary: bool = False) -> None:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if summary:
            label.setStyleSheet(
                "color:#182230; font-size:12.5px; background:#f8fafc;"
                "padding:8px 10px; border-radius:8px; border:1px solid #e1e7ef;"
            )
        else:
            label.setStyleSheet("color:#667085; font-size:11px; padding:1px 4px;")
        self.bottom_layout.insertWidget(self.bottom_layout.count() - 1, label)
        bar = self.bottom_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _format_seconds(self, seconds: float) -> str:
        if seconds < 1:
            return f"{seconds * 1000:.0f}ms"
        if seconds < 60:
            return f"{seconds:.1f}s"
        minutes = int(seconds // 60)
        rest = seconds - minutes * 60
        return f"{minutes}m {rest:.1f}s"

    # —— 事件处理（主线程）——

    def _on_moderator(self, reason: str) -> None:
        self._add_bottom_line(f"主持人：{reason}")

    def _on_timing(self, label: str, seconds: float) -> None:
        value = self._format_seconds(seconds)
        if label.endswith("总耗时"):
            self._last_total_timing = value
        for col in self._columns.values():
            name = col._member.get("name", "")
            if label.startswith(f"{name} "):
                col.set_status("失败" if "失败" in label else "完成", value)
                break
        self._add_bottom_line(f"耗时 · {label} · {value}")

    def _on_speaker_start(self, member_id: str, name: str) -> None:
        self._turn_count += 1
        self.status.setText(f"进行中 · 第 {self._turn_count} 次发言 · {name}")
        self._set_stage("running", f"第 {self._turn_count} 次发言 · {name}")
        col = self._columns.get(member_id)
        if col is not None:
            col.start_turn()

    def _on_delta(self, member_id: str, text: str) -> None:
        col = self._columns.get(member_id)
        if col is not None:
            col.append_delta(text)

    def _on_speaker_done(self, member_id: str, full: str) -> None:
        col = self._columns.get(member_id)
        if col is not None:
            col.finish_turn(full)

    def _on_summary(self, text: str) -> None:
        self.status.setText("正在整理总结")
        self._set_stage("summary", "最终报告已生成")
        self._latest_summary = text
        self.report_card.setVisible(True)
        self.report_body.setPlainText(text)
        self.report_meta.setText(f"{self._paradigm_label()} · {self._profile_label()}")
        self.report_note.clear()
        self.save_report_btn.setEnabled(True)
        self._add_bottom_line("总结完成，已生成最终报告。")

    def _paradigm_label(self) -> str:
        return "任务委派" if self._paradigm() == MODE_DELEGATE else "圆桌讨论"

    def _profile_label(self) -> str:
        return "深度模式" if self._profile() == PROFILE_DEEP else "快速模式"

    def _save_report_to_memory(self) -> None:
        if not self._latest_summary:
            self.report_note.setText("没有可保存的报告。")
            self.report_note.setStyleSheet("color:#c23b3b; font-size:11px;")
            return
        try:
            ok = memory.remember_conclusion(self._cur_topic, self._latest_summary)
        except Exception as e:  # noqa: BLE001
            self.report_note.setText(f"保存失败：{e}")
            self.report_note.setStyleSheet("color:#c23b3b; font-size:11px;")
            return
        if ok:
            self.save_report_btn.setEnabled(False)
            self.report_note.setText("已存入长期记忆。")
            self.report_note.setStyleSheet("color:#167947; font-size:11px;")
        else:
            self.report_note.setText("未保存，主题或报告为空。")
            self.report_note.setStyleSheet("color:#c23b3b; font-size:11px;")

    def _copy_report(self) -> None:
        if not self._latest_summary:
            self.report_note.setText("没有可复制的报告。")
            self.report_note.setStyleSheet("color:#c23b3b; font-size:11px;")
            return
        QApplication.clipboard().setText(self._latest_summary)
        self.report_note.setText("已复制。")
        self.report_note.setStyleSheet("color:#167947; font-size:11px;")

    def _add_save_conclusion_row(self, conclusion: str) -> None:
        """总结下方加一个「存入记忆」按钮——用户显式把结论沉进长期记忆。"""
        row = QWidget()
        row.setStyleSheet("background:transparent;")
        h = QHBoxLayout(row)
        h.setContentsMargins(2, 0, 2, 0)
        h.setSpacing(8)
        btn = QPushButton("把结论存入长期记忆")
        btn.setStyleSheet(
            "QPushButton{background:#eaf2ff; color:#1d4ed8; border:1px solid #c7d7fe;"
            "border-radius:8px; padding:5px 12px; font-size:12px;}"
            "QPushButton:hover{background:#dbeafe;}"
            "QPushButton:disabled{color:#98a2b3; background:#eef1f5; border-color:#dbe1e8;}"
        )
        note = QLabel("")
        note.setStyleSheet("color:#2f7d32; font-size:11px;")

        def save() -> None:
            try:
                ok = memory.remember_conclusion(self._cur_topic, conclusion)
            except Exception as e:  # noqa: BLE001
                note.setText(f"保存失败：{e}")
                note.setStyleSheet("color:#c23b3b; font-size:11px;")
                return
            if ok:
                btn.setDisabled(True)
                btn.setText("已存入记忆")
                note.setText("下次工作模式会把它当过往结论带上。")
            else:
                note.setText("没存（主题或结论为空）。")
                note.setStyleSheet("color:#c23b3b; font-size:11px;")

        btn.clicked.connect(save)
        h.addWidget(btn)
        h.addWidget(note, 1)
        self.bottom_layout.insertWidget(self.bottom_layout.count() - 1, row)
        bar = self.bottom_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_error(self, msg: str) -> None:
        self.status.setText("出错")
        self._set_stage("running", "运行出错")
        self._add_bottom_line(f"错误：{msg}")

    def _on_finished(self) -> None:
        self._set_running(False)
        self._discussion = None
        self._set_stage("done", f"总耗时 {self._last_total_timing}" if self._last_total_timing else "已结束")
        self.status.setText(f"结束 · 总耗时 {self._last_total_timing}" if self._last_total_timing else "结束。")

    def _cancel_running_discussion(self) -> None:
        if self._discussion:
            self._discussion.cancel()
            self._discussion = None
        self._running = False

    def reject(self) -> None:
        self._cancel_running_discussion()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._cancel_running_discussion()
        super().closeEvent(event)

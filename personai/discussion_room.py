"""新的完整讨论室：会议记录 / 报告工作台。

旧 DiscussionWindow 是“成员分栏会议室”。这个窗口改成更适合桌宠产品的形态：
左侧做会议设置，右侧按时间线呈现过程，最终报告提升为主要产物。
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt, Signal, QSize
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from . import delegation as delegation_engine
from . import discussion as discussion_engine
from . import members as members_store
from . import memory
from .member_edit_dialog import MemberEditDialog
from .member_avatar import MemberAvatar
from .provider_client import load_providers

from .log import get_logger

_log = get_logger("discussion_room")

MODE_DISCUSS = "discuss"
MODE_DELEGATE = "delegate"
PROFILE_FAST = "fast"
PROFILE_DEEP = "deep"
DISCUSS_FAST_TURNS = 5
DISCUSS_DEEP_TURNS = 8
DELEGATE_FAST_STEPS = 4
DELEGATE_DEEP_STEPS = 6
MEMBER_ITEM_HEIGHT = 72


class _RoomSignals(QObject):
    moderator = Signal(str)
    speaker_start = Signal(str, str)
    delta = Signal(str, str)
    speaker_done = Signal(str, str)
    summary = Signal(str)
    error = Signal(str)
    timing = Signal(str, float)
    finished = Signal()


class _StatusChip(QWidget):
    def __init__(self, member: dict, parent=None) -> None:
        super().__init__(parent)
        self.member = member
        self.setObjectName("roomStatusChip")
        self._build()
        self.set_status("等待")

    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(9, 7, 9, 7)
        root.setSpacing(8)
        root.addWidget(MemberAvatar(self.member, size=34))
        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        name = QLabel(self.member.get("name", ""))
        name.setStyleSheet("color:#f7f8fb; font-size:12px; font-weight:800;")
        self.state = QLabel("")
        self.state.setStyleSheet("color:#9aa0b2; font-size:10.5px;")
        text_col.addWidget(name)
        text_col.addWidget(self.state)
        root.addLayout(text_col, 1)
        self.dot = QLabel("")
        self.dot.setFixedSize(9, 9)
        root.addWidget(self.dot)

    def set_status(self, status: str, detail: str = "") -> None:
        tones = {
            "等待": ("#44495a", "#5a5a66", "#9aa0b2"),
            "发言中": ("#263448", "#3a4a5f", "#8cb4ff"),
            "完成": ("#243329", "#2e4938", "#7fe0a8"),
            "失败": ("#3a2428", "#5a3338", "#ff6b6b"),
        }
        bg, border, accent = tones.get(status, tones["等待"])
        self.setStyleSheet(
            f"QWidget#roomStatusChip{{background:{bg}; border:1px solid {border};"
            f"border-radius:10px; border-left:3px solid {accent};}}"
        )
        self.state.setText(detail or status)
        self.dot.setStyleSheet(f"background:{accent}; border-radius:4px;")


class _TimelineEntry(QWidget):
    def __init__(self, member: dict, turn_no: int, parent=None) -> None:
        super().__init__(parent)
        self.member = member
        self._text = ""
        self.setObjectName("timelineEntry")
        self._build(turn_no)

    def _build(self, turn_no: int) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        avatar_col = QVBoxLayout()
        avatar_col.setContentsMargins(0, 2, 0, 0)
        avatar_col.addWidget(MemberAvatar(self.member, size=38), 0, Qt.AlignmentFlag.AlignHCenter)
        avatar_col.addStretch(1)
        root.addLayout(avatar_col)

        card = QWidget()
        card.setObjectName("timelineCard")
        tint = self.member.get("tint") or "#8cb4ff"
        card.setStyleSheet(
            f"QWidget#timelineCard{{background:#34343f; border:1px solid #44495a;"
            f"border-radius:12px; border-left:3px solid {tint};}}"
        )
        card_l = QVBoxLayout(card)
        card_l.setContentsMargins(12, 9, 12, 10)
        card_l.setSpacing(7)

        head = QHBoxLayout()
        name = QLabel(self.member.get("name", ""))
        name.setStyleSheet("color:#f7f8fb; font-size:12.5px; font-weight:800;")
        self.meta = QLabel(f"第 {turn_no} 次发言")
        self.meta.setStyleSheet("color:#9aa0b2; font-size:11px;")
        head.addWidget(name)
        head.addWidget(self.meta, 1)
        card_l.addLayout(head)

        self.body = QLabel("正在发言...")
        self.body.setWordWrap(True)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.setStyleSheet("color:#f0f0f4; font-size:12.5px; line-height:150%;")
        card_l.addWidget(self.body)
        root.addWidget(card, 1)

    def append_delta(self, text: str) -> None:
        self._text += text
        self.body.setText(self._text + "▍")

    def finish(self, full: str) -> None:
        value = full or self._text
        self.body.setText(value or "（无内容）")
        self.meta.setText(self.meta.text() + " · 完成")


class DiscussionRoomWindow(QDialog):
    """完整讨论室 — frameless 悬浮卡片(第1步:窗口标志+拖拽,保持原布局浅色)。"""

    def __init__(self, parent=None, mode: str = "work") -> None:
        super().__init__(parent)
        self._mode = mode
        self._running = False
        self._handle = None
        self._members: list[dict] = []
        self._status_chips: dict[str, _StatusChip] = {}
        self._current_card: _TimelineEntry | None = None
        self._current_member_id = ""
        self._turn_count = 0
        self._last_total_timing = ""
        self._latest_summary = ""
        self._cur_topic = ""
        self._drag_pos = None  # 拖拽起点

        self._signals = _RoomSignals()
        self._signals.moderator.connect(self._on_moderator)
        self._signals.speaker_start.connect(self._on_speaker_start)
        self._signals.delta.connect(self._on_delta)
        self._signals.speaker_done.connect(self._on_speaker_done)
        self._signals.summary.connect(self._on_summary)
        self._signals.error.connect(self._on_error)
        self._signals.timing.connect(self._on_timing)
        self._signals.finished.connect(self._on_finished)

        # Frameless 悬浮窗设置
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(600, 720)
        self._build_ui()
        self._reload_members()
        self._center_on_screen()

    def _build_ui(self) -> None:
        # === 第2步:深色配色(chat_panel风格),保持布局不变 ===
        self.setObjectName("discussionRoom")
        self.setStyleSheet("QWidget#discussionRoom{background:transparent;}")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(0)

        # 内层深色卡片
        card = QWidget()
        card.setObjectName("discussionCard")
        card.setStyleSheet(
            "QWidget#discussionCard{background:#20202a; border:1px solid #3a3a46; border-radius:16px;}"
            "QWidget{font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI';}"
            "QPushButton{background:#2a2f3d; color:#aeb5c8; border:1px solid #44495a;"
            "border-radius:8px; padding:6px 10px; font-size:12px;}"
            "QPushButton:hover{background:#3a3a46; border-color:#5a5a66;}"
            "QPushButton:pressed{background:#34343f;}"
            "QPushButton:disabled{background:#23232c; color:#5a5a66; border-color:#34343f;}"
            "QPlainTextEdit{background:#14141c; color:#f4f4f8; border:1px solid #5f6270;"
            "border-radius:10px; padding:8px 10px; font-size:12.5px;}"
            "QPlainTextEdit:focus{border-color:#78b4ff;}"
            "QComboBox{background:#23232c; color:#f7f8fb; border:1px solid #44495a;"
            "border-radius:8px; padding:5px 9px; font-size:12px;}"
            "QComboBox::drop-down{border:none;}"
            "QComboBox QAbstractItemView{background:#23232c; color:#f7f8fb;"
            "selection-background-color:#263448; border:1px solid #44495a;}"
            "QScrollBar:vertical{background:transparent;width:7px;}"
            "QScrollBar::handle:vertical{background:#5a5a66;border-radius:3px;}"
        )
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        # 自定义拖拽标题栏(深色)
        self.drag_bar = QWidget()
        self.drag_bar.setObjectName("dragBar")
        self.drag_bar.setFixedHeight(40)
        self.drag_bar.setStyleSheet("QWidget#dragBar{background:transparent;}")
        drag_layout = QHBoxLayout(self.drag_bar)
        drag_layout.setContentsMargins(16, 0, 12, 0)
        drag_layout.setSpacing(0)

        drag_title = QLabel("讨论室")
        drag_title.setStyleSheet("color:#f7f8fb; font-size:13px; font-weight:600;")
        drag_layout.addWidget(drag_title)
        drag_layout.addStretch(1)

        close_btn = QPushButton("×")
        close_btn.setFixedSize(24, 24)
        close_btn.setStyleSheet(
            "QPushButton{background:#2a2f3d; color:#aeb5c8; border:none; border-radius:12px;"
            "font-size:16px; font-weight:bold; padding:0;}"
            "QPushButton:hover{background:#3a3a46; color:#f7f8fb;}"
        )
        close_btn.clicked.connect(self.reject)
        drag_layout.addWidget(close_btn)
        card_layout.addWidget(self.drag_bar)

        # 原有内容区(保持原布局不变)
        content_wrapper = QWidget()
        content_wrapper.setStyleSheet("background:transparent;")
        root = QHBoxLayout(content_wrapper)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setStyleSheet("QSplitter::handle{background:transparent; width:8px;}")
        root.addWidget(splitter)

        left_panel = QWidget()
        left_panel.setObjectName("setupPanel")
        left_panel.setStyleSheet(
            "QWidget#setupPanel{background:#23232c; border:1px solid #3a3a46; border-radius:14px;}"
        )
        left = QVBoxLayout(left_panel)
        left.setContentsMargins(14, 14, 14, 14)
        left.setSpacing(10)

        title = QLabel("会议设置")
        title.setStyleSheet("color:#f7f8fb; font-size:16px; font-weight:900;")
        left.addWidget(title)
        hint = QLabel("这里负责配置；右侧只看过程和报告。")
        hint.setStyleSheet("color:#9aa0b2; font-size:11px;")
        left.addWidget(hint)

        self.topic_input = QPlainTextEdit()
        self.topic_input.setPlaceholderText("输入讨论主题或委派任务")
        self.topic_input.setMaximumHeight(96)
        self.topic_input.textChanged.connect(self._update_start_state)
        left.addWidget(self.topic_input)

        template_row = QHBoxLayout()
        template_row.setSpacing(6)
        for key, label in (
            ("review", "评审"),
            ("refactor", "重构"),
            ("debate", "辩论"),
            ("delegate", "拆解"),
        ):
            btn = QPushButton(label)
            btn.clicked.connect(lambda _checked=False, k=key: self._apply_template(k))
            template_row.addWidget(btn)
        left.addLayout(template_row)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.discuss_btn = self._seg_button("圆桌讨论")
        self.delegate_btn = self._seg_button("任务委派")
        self.discuss_btn.setChecked(True)
        for btn in (self.discuss_btn, self.delegate_btn):
            self.mode_group.addButton(btn)
            btn.clicked.connect(self._on_mode_changed)
            mode_row.addWidget(btn)
        left.addLayout(mode_row)

        profile_row = QHBoxLayout()
        profile_row.setSpacing(8)
        self.profile_group = QButtonGroup(self)
        self.profile_group.setExclusive(True)
        self.fast_btn = self._seg_button("快速")
        self.deep_btn = self._seg_button("深度")
        self.fast_btn.setChecked(True)
        for btn in (self.fast_btn, self.deep_btn):
            self.profile_group.addButton(btn)
            btn.clicked.connect(self._refresh_estimate)
            profile_row.addWidget(btn)
        left.addLayout(profile_row)

        self.estimate_label = QLabel("")
        self.estimate_label.setWordWrap(True)
        self.estimate_label.setStyleSheet("color:#9aa0b2; font-size:11px;")
        left.addWidget(self.estimate_label)

        self.member_state = QLabel("")
        self.member_state.setWordWrap(True)
        self.member_state.setStyleSheet("color:#9aa0b2; font-size:11px;")
        left.addWidget(self.member_state)

        self.member_list = QListWidget()
        self.member_list.itemChanged.connect(lambda _i: self._update_member_status())
        self.member_list.itemDoubleClicked.connect(lambda _i: self._edit_member())
        self.member_list.setStyleSheet(
            "QListWidget{background:#1a1d23; color:#f7f8fb; border:1px solid #34343f;"
            "border-radius:10px; outline:none; padding:3px;}"
            "QListWidget::item{border-bottom:1px solid #2a2f3d; border-radius:7px; margin:1px;}"
            "QListWidget::item:hover{background:#2a3040;}"
            "QListWidget::item:selected{background:#263448; color:#f7f8fb;}"
        )
        left.addWidget(self.member_list, 1)

        select_row = QHBoxLayout()
        select_all = QPushButton("全选")
        select_all.clicked.connect(lambda: self._set_all_members_checked(True))
        select_none = QPushButton("清空")
        select_none.clicked.connect(lambda: self._set_all_members_checked(False))
        select_row.addWidget(select_all)
        select_row.addWidget(select_none)
        left.addLayout(select_row)

        member_buttons = QHBoxLayout()
        add_btn = QPushButton("添加")
        add_btn.clicked.connect(self._add_member)
        edit_btn = QPushButton("编辑")
        edit_btn.clicked.connect(self._edit_member)
        del_btn = QPushButton("删除")
        del_btn.clicked.connect(self._remove_member)
        member_buttons.addWidget(add_btn)
        member_buttons.addWidget(edit_btn)
        member_buttons.addWidget(del_btn)
        left.addLayout(member_buttons)

        self.moderator_label = QLabel("主持人模型")
        self.moderator_label.setStyleSheet("color:#9aa0b2; font-size:11px;")
        left.addWidget(self.moderator_label)
        self.moderator_combo = QComboBox()
        self.moderator_combo.addItem("默认模型", "")
        for p in load_providers():
            label = f"{p.name} ({p.model})" if p.model else p.name
            self.moderator_combo.addItem(label, p.id)
        saved = discussion_engine.get_moderator_provider_id()
        idx = self.moderator_combo.findData(saved)
        self.moderator_combo.setCurrentIndex(max(idx, 0))
        self.moderator_combo.currentIndexChanged.connect(self._on_moderator_changed)
        left.addWidget(self.moderator_combo)

        self.start_btn = QPushButton("开始讨论")
        self.start_btn.setStyleSheet(
            "QPushButton{background:#332b20; color:#f4d06f; border:1px solid #6b5c2b;"
            "border-radius:10px; padding:9px 14px; font-size:13px; font-weight:900;}"
            "QPushButton:hover{background:#413523; border-color:#6b5c2b;}"
            "QPushButton:disabled{background:#23232c; border-color:#34343f; color:#5a5a66;}"
        )
        self.start_btn.clicked.connect(self._toggle)
        left.addWidget(self.start_btn)
        left_panel.setMinimumWidth(320)
        left_panel.setMaximumWidth(360)
        splitter.addWidget(left_panel)

        right_panel = QWidget()
        right = QVBoxLayout(right_panel)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(10)

        header = QWidget()
        header.setObjectName("roomHeader")
        header.setStyleSheet(
            "QWidget#roomHeader{background:#23232c; border:1px solid #3a3a46; border-radius:14px;}"
        )
        header_l = QHBoxLayout(header)
        header_l.setContentsMargins(14, 11, 14, 11)
        header_l.setSpacing(10)
        head_text = QVBoxLayout()
        head_text.setContentsMargins(0, 0, 0, 0)
        page_title = QLabel("会议记录")
        page_title.setStyleSheet("color:#f7f8fb; font-size:16px; font-weight:900;")
        self.room_subtitle = QLabel("过程按时间线呈现，最终报告会置顶显示。")
        self.room_subtitle.setStyleSheet("color:#9aa0b2; font-size:11px;")
        head_text.addWidget(page_title)
        head_text.addWidget(self.room_subtitle)
        header_l.addLayout(head_text, 1)
        self.stage_badge = QLabel("")
        self.stage_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_l.addWidget(self.stage_badge)
        self.stage_detail = QLabel("")
        self.stage_detail.setStyleSheet("color:#9aa0b2; font-size:11px;")
        header_l.addWidget(self.stage_detail)
        right.addWidget(header)

        self.report_card = QWidget()
        self.report_card.setObjectName("roomReportCard")
        self.report_card.setVisible(False)
        self.report_card.setStyleSheet(
            "QWidget#roomReportCard{background:#23232c; border:1px solid #3a4a5f; border-radius:14px;}"
        )
        report_l = QVBoxLayout(self.report_card)
        report_l.setContentsMargins(14, 11, 14, 12)
        report_l.setSpacing(8)
        report_head = QHBoxLayout()
        report_title = QLabel("最终报告")
        report_title.setStyleSheet("color:#f7f8fb; font-size:14px; font-weight:900;")
        self.report_meta = QLabel("")
        self.report_meta.setStyleSheet("color:#9aa0b2; font-size:11px;")
        report_head.addWidget(report_title)
        report_head.addWidget(self.report_meta, 1)
        report_l.addLayout(report_head)
        self.report_body = QPlainTextEdit()
        self.report_body.setReadOnly(True)
        self.report_body.setMaximumHeight(150)
        report_l.addWidget(self.report_body)
        report_actions = QHBoxLayout()
        self.copy_report_btn = QPushButton("复制")
        self.copy_report_btn.clicked.connect(self._copy_report)
        self.save_report_btn = QPushButton("存入长期记忆")
        self.save_report_btn.clicked.connect(self._save_report)
        self.report_note = QLabel("")
        self.report_note.setStyleSheet("color:#7fe0a8; font-size:11px;")
        report_actions.addWidget(self.copy_report_btn)
        report_actions.addWidget(self.save_report_btn)
        report_actions.addWidget(self.report_note, 1)
        report_l.addLayout(report_actions)
        right.addWidget(self.report_card)

        roster_card = QWidget()
        roster_card.setObjectName("rosterCard")
        roster_card.setStyleSheet(
            "QWidget#rosterCard{background:#23232c; border:1px solid #3a3a46; border-radius:14px;}"
        )
        roster_l = QVBoxLayout(roster_card)
        roster_l.setContentsMargins(12, 10, 12, 10)
        roster_l.setSpacing(8)
        roster_title = QLabel("成员状态")
        roster_title.setStyleSheet("color:#f7f8fb; font-size:12.5px; font-weight:900;")
        roster_l.addWidget(roster_title)
        self.roster_layout = QHBoxLayout()
        self.roster_layout.setContentsMargins(0, 0, 0, 0)
        self.roster_layout.setSpacing(8)
        self.roster_layout.addStretch(1)
        roster_l.addLayout(self.roster_layout)
        right.addWidget(roster_card)

        self.timeline_scroll = QScrollArea()
        self.timeline_scroll.setWidgetResizable(True)
        self.timeline_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.timeline_scroll.setStyleSheet(
            "QScrollArea{background:#20202a; border:1px solid #3a3a46; border-radius:14px;}"
        )
        self.timeline_host = QWidget()
        self.timeline_host.setStyleSheet("background:transparent;")
        self.timeline_layout = QVBoxLayout(self.timeline_host)
        self.timeline_layout.setContentsMargins(14, 14, 14, 14)
        self.timeline_layout.setSpacing(12)
        self.empty_state = QLabel("等待开始。左侧设置主题和成员后，讨论过程会出现在这里。")
        self.empty_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_state.setWordWrap(True)
        self.empty_state.setStyleSheet(
            "color:#9aa0b2; background:#23232c; border:1px dashed #44495a;"
            "border-radius:12px; padding:40px 20px; font-size:12.5px;"
        )
        self.timeline_layout.addWidget(self.empty_state)
        self.timeline_layout.addStretch(1)
        self.timeline_scroll.setWidget(self.timeline_host)
        right.addWidget(self.timeline_scroll, 1)

        self.event_scroll = QScrollArea()
        self.event_scroll.setWidgetResizable(True)
        self.event_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.event_scroll.setMaximumHeight(104)
        self.event_scroll.setStyleSheet(
            "QScrollArea{background:#23232c; border:1px solid #3a3a46; border-radius:12px;}"
        )
        self.event_host = QWidget()
        self.event_host.setStyleSheet("background:#23232c;")
        self.event_layout = QVBoxLayout(self.event_host)
        self.event_layout.setContentsMargins(10, 7, 10, 7)
        self.event_layout.setSpacing(4)
        self.event_layout.addStretch(1)
        self.event_scroll.setWidget(self.event_host)
        right.addWidget(self.event_scroll)
        self.event_scroll.setVisible(False)

        self.status = QLabel("")
        self.status.setStyleSheet("color:#9aa0b2; font-size:11px;")
        right.addWidget(self.status)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(1, 1)

        # 收尾:包装原内容区到卡片,挂到外层布局
        card_layout.addWidget(content_wrapper)
        outer.addWidget(card)

        self._set_stage("prepare", "等待开始")

    def _seg_button(self, text: str) -> QPushButton:
        btn = QPushButton(text)
        btn.setCheckable(True)
        btn.setStyleSheet(
            "QPushButton{background:#2a2f3d; color:#9aa0b2; border:1px solid #44495a;"
            "border-radius:8px; padding:6px 10px; font-size:12px; font-weight:800;}"
            "QPushButton:hover{background:#3a3a46; border-color:#5a5a66;}"
            "QPushButton:checked{background:#263448; color:#8cb4ff; border-color:#3a4a5f;}"
            "QPushButton:disabled{color:#5a5a66; background:#23232c; border-color:#34343f;}"
        )
        return btn

    def set_topic(self, topic: str) -> None:
        if topic and not self._running:
            self.topic_input.setPlainText(topic)

    def _apply_template(self, key: str) -> None:
        templates = {
            "review": (MODE_DISCUSS, "帮我评审这段代码/这个改动：重点看潜在 bug、可维护性、边界情况和是否需要补测试。"),
            "refactor": (MODE_DISCUSS, "评估是否应该重构这块代码：请讨论收益、风险、范围、替代方案和最小可执行下一步。"),
            "debate": (MODE_DISCUSS, "围绕这个方案做一次正反讨论：请分别提出支持理由、反对风险，并给出折中结论。"),
            "delegate": (MODE_DELEGATE, "把这个任务拆成少量可执行步骤并分工完成：请先拆解，再分别产出结果，最后汇总。"),
        }
        mode, text = templates.get(key, templates["refactor"])
        self.discuss_btn.setChecked(mode == MODE_DISCUSS)
        self.delegate_btn.setChecked(mode == MODE_DELEGATE)
        self.topic_input.setPlainText(text)
        self._on_mode_changed()

    def _paradigm(self) -> str:
        return MODE_DELEGATE if self.delegate_btn.isChecked() else MODE_DISCUSS

    def _profile(self) -> str:
        return PROFILE_DEEP if self.deep_btn.isChecked() else PROFILE_FAST

    def _discussion_turns(self) -> int:
        return DISCUSS_DEEP_TURNS if self._profile() == PROFILE_DEEP else DISCUSS_FAST_TURNS

    def _delegation_steps(self) -> int:
        return DELEGATE_DEEP_STEPS if self._profile() == PROFILE_DEEP else DELEGATE_FAST_STEPS

    def _checked_ids(self) -> set[str]:
        ids = set()
        for i in range(self.member_list.count()):
            item = self.member_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                ids.add(item.data(Qt.ItemDataRole.UserRole))
        return ids

    def _reload_members(self) -> None:
        checked = self._checked_ids() if hasattr(self, "member_list") else set()
        self._members = members_store.list_members()
        self.member_list.clear()
        for member in self._members:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, member["id"])
            item.setToolTip((member.get("persona") or "未填写立场 / 视角").strip())
            item.setSizeHint(QSize(0, MEMBER_ITEM_HEIGHT))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if not checked or member["id"] in checked else Qt.CheckState.Unchecked)
            self.member_list.addItem(item)
            self.member_list.setItemWidget(item, self._member_list_widget(member))
        self._update_member_status()

    def _member_list_widget(self, member: dict) -> QWidget:
        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(8)
        layout.addWidget(MemberAvatar(member, size=38))
        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        name = QLabel(member.get("name", ""))
        name.setStyleSheet("color:#111827; font-size:12.5px; font-weight:800;")
        provider = QLabel(self._provider_label(member.get("providerId", "")))
        provider.setStyleSheet("color:#667085; font-size:11px;")
        text_col.addWidget(name)
        text_col.addWidget(provider)
        layout.addLayout(text_col, 1)
        tint = QLabel("")
        tint.setFixedSize(9, 30)
        tint.setStyleSheet(f"background:{member.get('tint') or '#2563eb'}; border-radius:4px;")
        layout.addWidget(tint)
        return row

    def _provider_label(self, provider_id: str) -> str:
        if not provider_id:
            return "默认模型"
        for p in load_providers():
            if p.id == provider_id:
                return f"模型：{p.name}"
        return "默认模型"

    def _set_all_members_checked(self, checked: bool) -> None:
        self.member_list.blockSignals(True)
        try:
            state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            for i in range(self.member_list.count()):
                self.member_list.item(i).setCheckState(state)
        finally:
            self.member_list.blockSignals(False)
        self._update_member_status()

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
        if QMessageBox.question(self, "删除成员", f"删除成员「{member['name']}」？") != QMessageBox.StandardButton.Yes:
            return
        members_store.remove_member(member["id"])
        self._reload_members()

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
            self.member_state.setStyleSheet("color:#ff6b6b; font-size:11px;")
        else:
            self.member_state.setText(f"已选 {selected} / 共 {total}，{mode_label}至少需要 {min_n} 个成员。")
            self.member_state.setStyleSheet("color:#7fe0a8; font-size:11px;" if ready else "color:#f4d06f; font-size:11px;")
        self._refresh_estimate()
        self._update_start_state()

    def _estimated_call_range(self) -> tuple[int, int]:
        selected = len(self._checked_ids())
        if self._paradigm() == MODE_DELEGATE:
            steps = self._delegation_steps()
            return 1 + min(steps, max(1, selected)) + 1, 1 + steps + 1
        warmup = min(self._discussion_turns(), max(1, selected))
        extra = max(0, self._discussion_turns() - selected)
        return warmup + (1 if extra else 0) + 1, self._discussion_turns() + extra + 1

    def _refresh_estimate(self) -> None:
        if not hasattr(self, "estimate_label"):
            return
        profile = "深度" if self._profile() == PROFILE_DEEP else "快速"
        detail = f"最多 {self._delegation_steps()} 个子任务" if self._paradigm() == MODE_DELEGATE else f"最多 {self._discussion_turns()} 轮发言"
        low, high = self._estimated_call_range()
        calls = f"{low} 次" if low == high else f"{low}-{high} 次"
        self.estimate_label.setText(f"{profile}模式 · {detail} · 预计约 {calls}模型调用")
        self._update_start_state()

    def _on_mode_changed(self) -> None:
        if self._running:
            return
        is_delegate = self._paradigm() == MODE_DELEGATE
        self.start_btn.setText("开始委派" if is_delegate else "开始讨论")
        self.moderator_label.setEnabled(not is_delegate)
        self.moderator_combo.setEnabled(not is_delegate)
        self._update_member_status()

    def _update_start_state(self) -> None:
        if not hasattr(self, "start_btn"):
            return
        if self._running:
            self.start_btn.setEnabled(True)
            return
        min_n = 1 if self._paradigm() == MODE_DELEGATE else 2
        self.start_btn.setEnabled(bool(self.topic_input.toPlainText().strip()) and len(self._checked_ids()) >= min_n)

    def _on_moderator_changed(self, *_args) -> None:
        try:
            discussion_engine.set_moderator_provider_id(self.moderator_combo.currentData() or "")
        except Exception as e:  # noqa: BLE001
            _log.warning(f"保存主持人模型失败: {e}")

    def _set_stage(self, stage: str, detail: str = "") -> None:
        labels = {"prepare": "准备", "running": "进行中", "summary": "整理报告", "done": "完成", "error": "出错"}
        tones = {
            "prepare": ("#2a2f3d", "#9aa0b2", "#44495a"),
            "running": ("#263448", "#8cb4ff", "#3a4a5f"),
            "summary": ("#3a2f1a", "#f4d06f", "#6b5c2b"),
            "done": ("#243329", "#7fe0a8", "#2e4938"),
            "error": ("#3a2428", "#ff6b6b", "#5a3338"),
        }
        bg, fg, border = tones.get(stage, tones["prepare"])
        self.stage_badge.setText(labels.get(stage, "准备"))
        self.stage_badge.setStyleSheet(
            f"background:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:10px; padding:4px 10px; font-size:11px; font-weight:900;"
        )
        self.stage_detail.setText(detail)

    def _toggle(self) -> None:
        if self._running:
            self._stop()
        else:
            self._start()

    def _start(self) -> None:
        if self._running:
            return
        topic = self.topic_input.toPlainText().strip()
        if not topic:
            QMessageBox.information(self, "缺少内容", "先输入一个讨论主题或任务。")
            return
        checked = self._checked_ids()
        participants = [m for m in self._members if m["id"] in checked]
        min_n = 1 if self._paradigm() == MODE_DELEGATE else 2
        if len(participants) < min_n:
            QMessageBox.information(self, "成员不足", f"至少勾选 {min_n} 个成员。")
            return

        self._cur_topic = topic
        self._latest_summary = ""
        self._turn_count = 0
        self._last_total_timing = ""
        self._current_card = None
        self._current_member_id = ""
        self.report_card.setVisible(False)
        self.report_body.clear()
        self.report_note.clear()
        self.save_report_btn.setEnabled(True)
        self._clear_session()
        self._build_roster(participants)
        self._add_event(("任务：" if self._paradigm() == MODE_DELEGATE else "主题：") + topic)
        self._set_running(True)
        self._set_stage("running", "等待第一位成员")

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
        if self._paradigm() == MODE_DELEGATE:
            self._handle = delegation_engine.run_delegation(topic, participants, events, max_steps=self._delegation_steps(), mode=self._mode)
        else:
            self._handle = discussion_engine.run_discussion(
                topic,
                participants,
                events,
                max_turns=self._discussion_turns(),
                mode=self._mode,
                moderator_provider_id=self.moderator_combo.currentData() or "",
            )

    def _stop(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
        self.status.setText("正在停止...")
        self.start_btn.setText("停止中")
        self.start_btn.setEnabled(False)

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.start_btn.setText("停止" if running else ("开始委派" if self._paradigm() == MODE_DELEGATE else "开始讨论"))
        self.topic_input.setEnabled(not running)
        self.member_list.setEnabled(not running)
        self.discuss_btn.setEnabled(not running)
        self.delegate_btn.setEnabled(not running)
        self.fast_btn.setEnabled(not running)
        self.deep_btn.setEnabled(not running)
        self.moderator_combo.setEnabled(not running and self._paradigm() == MODE_DISCUSS)
        self.status.setText("进行中" if running else "")
        self._update_start_state()

    def _clear_session(self) -> None:
        while self.timeline_layout.count() > 1:
            item = self.timeline_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        while self.event_layout.count() > 1:
            item = self.event_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self.event_scroll.setVisible(False)
        while self.roster_layout.count() > 1:
            item = self.roster_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self._status_chips = {}
        self.empty_state.setVisible(True)

    def _build_roster(self, participants: list[dict]) -> None:
        self.empty_state.setVisible(False)
        for member in participants:
            chip = _StatusChip(member)
            self.roster_layout.insertWidget(self.roster_layout.count() - 1, chip)
            self._status_chips[member["id"]] = chip

    def _add_event(self, text: str) -> None:
        self.event_scroll.setVisible(True)
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setStyleSheet("color:#9aa0b2; font-size:11px; padding:1px 4px;")
        self.event_layout.insertWidget(self.event_layout.count() - 1, label)
        bar = self.event_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _format_seconds(self, seconds: float) -> str:
        if seconds < 1:
            return f"{seconds * 1000:.0f}ms"
        if seconds < 60:
            return f"{seconds:.1f}s"
        minutes = int(seconds // 60)
        rest = seconds - minutes * 60
        return f"{minutes}m {rest:.1f}s"

    def _on_moderator(self, reason: str) -> None:
        self._add_event("主持人：" + reason)

    def _on_speaker_start(self, member_id: str, name: str) -> None:
        self._turn_count += 1
        self._current_member_id = member_id
        member = next((m for m in self._members if m["id"] == member_id), {"id": member_id, "name": name})
        for mid, chip in self._status_chips.items():
            if mid == member_id:
                chip.set_status("发言中")
            elif chip.state.text() == "发言中":
                chip.set_status("等待")
        card = _TimelineEntry(member, self._turn_count)
        self.timeline_layout.insertWidget(self.timeline_layout.count() - 1, card)
        self._current_card = card
        self._set_stage("running", f"第 {self._turn_count} 次发言 · {name}")
        self.status.setText(f"进行中 · {name} 发言")
        bar = self.timeline_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_delta(self, member_id: str, text: str) -> None:
        if self._current_card is not None and member_id == self._current_member_id:
            self._current_card.append_delta(text)

    def _on_speaker_done(self, member_id: str, full: str) -> None:
        if self._current_card is not None and member_id == self._current_member_id:
            self._current_card.finish(full)
        chip = self._status_chips.get(member_id)
        if chip is not None:
            chip.set_status("完成")

    def _on_timing(self, label: str, seconds: float) -> None:
        value = self._format_seconds(seconds)
        if label.endswith("总耗时"):
            self._last_total_timing = value
        for chip in self._status_chips.values():
            name = chip.member.get("name", "")
            if label.startswith(f"{name} "):
                chip.set_status("失败" if "失败" in label else "完成", value)
                break
        self._add_event(f"耗时 · {label} · {value}")

    def _on_summary(self, text: str) -> None:
        self._latest_summary = text
        self._set_stage("summary", "最终报告已生成")
        self.report_card.setVisible(True)
        self.report_body.setPlainText(text)
        self.report_meta.setText(("任务委派" if self._paradigm() == MODE_DELEGATE else "圆桌讨论") + " · " + ("深度模式" if self._profile() == PROFILE_DEEP else "快速模式"))
        self.report_note.clear()
        self.save_report_btn.setEnabled(True)
        self._add_event("总结完成，已生成最终报告。")

    def _on_error(self, msg: str) -> None:
        self._set_stage("error", "运行出错")
        self.status.setText("出错")
        self._add_event("错误：" + msg)

    def _on_finished(self) -> None:
        self._handle = None
        self._set_running(False)
        self._set_stage("done", f"总耗时 {self._last_total_timing}" if self._last_total_timing else "已结束")
        self.status.setText(f"结束 · 总耗时 {self._last_total_timing}" if self._last_total_timing else "结束")

    def _copy_report(self) -> None:
        if not self._latest_summary:
            self.report_note.setText("没有可复制的报告。")
            self.report_note.setStyleSheet("color:#ff6b6b; font-size:11px;")
            return
        QApplication.clipboard().setText(self._latest_summary)
        self.report_note.setText("已复制。")
        self.report_note.setStyleSheet("color:#7fe0a8; font-size:11px;")

    def _save_report(self) -> None:
        if not self._latest_summary:
            self.report_note.setText("没有可保存的报告。")
            self.report_note.setStyleSheet("color:#ff6b6b; font-size:11px;")
            return
        try:
            ok = memory.remember_conclusion(self._cur_topic, self._latest_summary)
        except Exception as e:  # noqa: BLE001
            self.report_note.setText(f"保存失败：{e}")
            self.report_note.setStyleSheet("color:#ff6b6b; font-size:11px;")
            return
        if ok:
            self.save_report_btn.setEnabled(False)
            self.report_note.setText("已存入长期记忆。")
            self.report_note.setStyleSheet("color:#7fe0a8; font-size:11px;")
        else:
            self.report_note.setText("未保存，主题或报告为空。")
            self.report_note.setStyleSheet("color:#ff6b6b; font-size:11px;")

    def _cancel_running(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        self._running = False

    def _center_on_screen(self) -> None:
        """窗口居中到主屏幕。"""
        from PySide6.QtGui import QGuiApplication
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.move((screen.width() - self.width()) // 2, (screen.height() - self.height()) // 2)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        """记录拖拽起点(仅在拖拽栏区域)。"""
        if event.button() == Qt.MouseButton.LeftButton and hasattr(self, "drag_bar"):
            if self.drag_bar.geometry().contains(event.pos()):
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        """拖拽窗口。"""
        if event.buttons() == Qt.MouseButton.LeftButton and self._drag_pos is not None:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        """清除拖拽状态。"""
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = None
        super().mouseReleaseEvent(event)

    def reject(self) -> None:
        self._cancel_running()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._cancel_running()
        super().closeEvent(event)

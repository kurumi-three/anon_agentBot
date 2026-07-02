"""桌宠旁边的轻量会议面板。

完整的 DiscussionWindow 更适合配置和查看全过程；这个面板负责桌宠体验：
用户输入主题，桌宠拉默认成员开小会，运行中只呈现进度，结束后优先给报告。
"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import delegation as delegation_engine
from . import discussion as discussion_engine
from . import members as members_store
from . import memory
from .member_avatar import MemberAvatar

MODE_DISCUSS = "discuss"
MODE_DELEGATE = "delegate"
PROFILE_FAST = "fast"
PROFILE_DEEP = "deep"
DISCUSS_FAST_TURNS = 5
DISCUSS_DEEP_TURNS = 8
DELEGATE_FAST_STEPS = 4
DELEGATE_DEEP_STEPS = 6
MAX_MINI_MEMBERS = 3


class _Signals(QObject):
    moderator = Signal(str)
    speaker_start = Signal(str, str)
    delta = Signal(str, str)
    speaker_done = Signal(str, str)
    summary = Signal(str)
    error = Signal(str)
    timing = Signal(str, float)
    finished = Signal()


class _MiniMemberChip(QWidget):
    """面板里的成员状态条：头像 + 名字 + 当前状态。"""

    def __init__(self, member: dict, parent=None) -> None:
        super().__init__(parent)
        self.member = member
        self.setObjectName("miniMemberChip")
        self._build()
        self.set_state("等待")

    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(8, 7, 8, 7)
        root.setSpacing(8)

        root.addWidget(MemberAvatar(self.member, size=32), 0)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        self.name_label = QLabel(self.member.get("name", ""))
        self.name_label.setStyleSheet("color:#111827; font-size:12px; font-weight:700;")
        self.state_label = QLabel("")
        self.state_label.setStyleSheet("color:#667085; font-size:10.5px;")
        text_col.addWidget(self.name_label)
        text_col.addWidget(self.state_label)
        root.addLayout(text_col, 1)

        self.dot = QLabel("")
        self.dot.setFixedSize(9, 9)
        root.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_state(self, state: str, detail: str = "") -> None:
        tones = {
            "等待": ("#ffffff", "#d0d7e2", "#98a2b3"),
            "发言中": ("#eef4ff", "#9dbbf8", "#2563eb"),
            "完成": ("#edf9f1", "#b9e7ca", "#167947"),
            "失败": ("#fff0f0", "#f0b8b8", "#c23b3b"),
        }
        bg, border, accent = tones.get(state, tones["等待"])
        self.setStyleSheet(
            f"QWidget#miniMemberChip{{background:{bg}; border:1px solid {border};"
            f"border-radius:10px; border-left:3px solid {accent};}}"
        )
        self.state_label.setText(detail or state)
        self.dot.setStyleSheet(f"background:{accent}; border-radius:4px;")


class MeetingPanel(QWidget):
    """主桌宠旁边的轻量会议入口。"""

    status_changed = Signal(str, str)  # (stage, message)
    result_ready = Signal(str, str)    # (topic, summary)

    def __init__(
        self,
        parent=None,
        *,
        mode: str = "work",
        open_details: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(parent)
        self._mode = mode
        self._open_details = open_details
        self._running = False
        self._handle = None
        self._members: list[dict] = []
        self._chips: dict[str, _MiniMemberChip] = {}
        self._cur_topic = ""
        self._latest_summary = ""
        self._current_speaker = ""
        self._current_text = ""
        self._turn_count = 0
        self._last_total_timing = ""

        self._signals = _Signals()
        self._signals.moderator.connect(self._on_moderator)
        self._signals.speaker_start.connect(self._on_speaker_start)
        self._signals.delta.connect(self._on_delta)
        self._signals.speaker_done.connect(self._on_speaker_done)
        self._signals.summary.connect(self._on_summary)
        self._signals.error.connect(self._on_error)
        self._signals.timing.connect(self._on_timing)
        self._signals.finished.connect(self._on_finished)

        self.setWindowTitle("开个小会")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._build_ui()
        self._reload_members()
        self._set_stage("prepare", "输入主题后开始")
        self.resize(430, 520)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(0)

        card = QWidget()
        card.setObjectName("meetingPanel")
        card.setStyleSheet(
            "QWidget#meetingPanel{background:#f8fafc; border:1px solid #d9e2ef;"
            "border-radius:16px;}"
            "QWidget{font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI';}"
            "QPushButton{background:#ffffff; color:#344054; border:1px solid #d0d7e2;"
            "border-radius:8px; padding:6px 10px; font-size:12px;}"
            "QPushButton:hover{background:#f2f6fb; border-color:#b8c2cf;}"
            "QPushButton:pressed{background:#e8eef6;}"
            "QPushButton:disabled{background:#edf1f6; color:#98a2b3; border-color:#dbe1e8;}"
            "QPlainTextEdit{background:#ffffff; color:#111827; border:1px solid #d0d7e2;"
            "border-radius:10px; padding:8px 10px; font-size:12.5px;}"
            "QPlainTextEdit:focus{border-color:#2563eb;}"
            "QScrollBar:vertical{background:transparent;width:6px;}"
            "QScrollBar::handle:vertical{background:#c4cdd8;border-radius:3px;}"
        )
        outer.addWidget(card)

        root = QVBoxLayout(card)
        root.setContentsMargins(14, 12, 14, 14)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)
        title = QLabel("开个小会")
        title.setStyleSheet("color:#111827; font-size:16px; font-weight:800;")
        subtitle = QLabel("桌宠帮你拉成员讨论，结束后直接给结论")
        subtitle.setStyleSheet("color:#667085; font-size:11px;")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        header.addLayout(title_col, 1)
        self.stage_badge = QLabel("")
        self.stage_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.stage_badge)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.close)
        close_btn.setFixedWidth(58)
        header.addWidget(close_btn)
        root.addLayout(header)

        self.topic_input = QPlainTextEdit()
        self.topic_input.setPlaceholderText("输入要讨论的问题或要委派的任务")
        self.topic_input.setMaximumHeight(76)
        self.topic_input.textChanged.connect(self._update_start_state)
        root.addWidget(self.topic_input)

        template_row = QHBoxLayout()
        template_row.setSpacing(6)
        template_label = QLabel("模板")
        template_label.setStyleSheet("color:#667085; font-size:11px;")
        template_row.addWidget(template_label)
        for key, label in (
            ("review", "代码评审"),
            ("refactor", "重构评估"),
            ("debate", "方案辩论"),
            ("delegate", "任务拆解"),
        ):
            btn = QPushButton(label)
            btn.setFixedHeight(28)
            btn.clicked.connect(lambda _checked=False, k=key: self._apply_template(k))
            template_row.addWidget(btn)
        template_row.addStretch(1)
        root.addLayout(template_row)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.discuss_btn = self._seg_button("圆桌讨论")
        self.delegate_btn = self._seg_button("任务委派")
        self.discuss_btn.setProperty("mode", MODE_DISCUSS)
        self.delegate_btn.setProperty("mode", MODE_DELEGATE)
        self.discuss_btn.setChecked(True)
        for btn in (self.discuss_btn, self.delegate_btn):
            self.mode_group.addButton(btn)
            btn.clicked.connect(self._on_mode_changed)
            mode_row.addWidget(btn)
        mode_row.addStretch(1)
        self.detail_btn = QPushButton("完整讨论室")
        self.detail_btn.clicked.connect(self._open_detail_room)
        mode_row.addWidget(self.detail_btn)
        root.addLayout(mode_row)

        profile_row = QHBoxLayout()
        profile_row.setSpacing(8)
        self.profile_group = QButtonGroup(self)
        self.profile_group.setExclusive(True)
        self.fast_btn = self._seg_button("快速")
        self.deep_btn = self._seg_button("深度")
        self.fast_btn.setProperty("profile", PROFILE_FAST)
        self.deep_btn.setProperty("profile", PROFILE_DEEP)
        self.fast_btn.setChecked(True)
        for btn in (self.fast_btn, self.deep_btn):
            self.profile_group.addButton(btn)
            btn.clicked.connect(self._refresh_estimate)
            profile_row.addWidget(btn)
        self.estimate_label = QLabel("")
        self.estimate_label.setWordWrap(True)
        self.estimate_label.setStyleSheet("color:#667085; font-size:11px;")
        profile_row.addWidget(self.estimate_label, 1)
        root.addLayout(profile_row)

        self.member_hint = QLabel("")
        self.member_hint.setWordWrap(True)
        self.member_hint.setStyleSheet("color:#667085; font-size:11px;")
        root.addWidget(self.member_hint)

        self.members_layout = QVBoxLayout()
        self.members_layout.setContentsMargins(0, 0, 0, 0)
        self.members_layout.setSpacing(6)
        root.addLayout(self.members_layout)

        stage_row = QHBoxLayout()
        stage_row.setSpacing(6)
        self.stage_chips: dict[str, QLabel] = {}
        for key, label in (
            ("prepare", "准备"),
            ("running", "讨论"),
            ("summary", "报告"),
            ("done", "完成"),
        ):
            chip = QLabel(label)
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            stage_row.addWidget(chip)
            self.stage_chips[key] = chip
        self.stage_detail = QLabel("")
        self.stage_detail.setStyleSheet("color:#667085; font-size:11px;")
        stage_row.addWidget(self.stage_detail, 1)
        root.addLayout(stage_row)

        self.current_label = QLabel("等待开始")
        self.current_label.setWordWrap(True)
        self.current_label.setStyleSheet(
            "background:#ffffff; color:#182230; border:1px solid #dde5ef;"
            "border-radius:10px; padding:9px 10px; font-size:12px;"
        )
        root.addWidget(self.current_label)

        self.report_card = QWidget()
        self.report_card.setObjectName("miniReportCard")
        self.report_card.setVisible(False)
        self.report_card.setStyleSheet(
            "QWidget#miniReportCard{background:#ffffff; border:1px solid #c7d7fe;"
            "border-radius:12px;}"
        )
        report_l = QVBoxLayout(self.report_card)
        report_l.setContentsMargins(10, 9, 10, 10)
        report_l.setSpacing(7)
        report_title = QLabel("会议结论")
        report_title.setStyleSheet("color:#111827; font-size:13px; font-weight:800;")
        report_l.addWidget(report_title)
        self.report_body = QPlainTextEdit()
        self.report_body.setReadOnly(True)
        self.report_body.setMaximumHeight(128)
        report_l.addWidget(self.report_body)
        report_actions = QHBoxLayout()
        report_actions.setSpacing(8)
        self.copy_btn = QPushButton("复制")
        self.copy_btn.clicked.connect(self._copy_report)
        self.save_btn = QPushButton("存入记忆")
        self.save_btn.clicked.connect(self._save_report)
        self.note_label = QLabel("")
        self.note_label.setStyleSheet("color:#167947; font-size:11px;")
        report_actions.addWidget(self.copy_btn)
        report_actions.addWidget(self.save_btn)
        report_actions.addWidget(self.note_label, 1)
        report_l.addLayout(report_actions)
        root.addWidget(self.report_card)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.start_btn = QPushButton("开始")
        self.start_btn.setStyleSheet(
            "QPushButton{background:#2563eb; color:#ffffff; border:1px solid #2563eb;"
            "border-radius:9px; padding:8px 16px; font-size:12.5px; font-weight:800;}"
            "QPushButton:hover{background:#1d4ed8; border-color:#1d4ed8;}"
            "QPushButton:pressed{background:#1e40af; border-color:#1e40af;}"
            "QPushButton:disabled{background:#c8d3e3; color:#ffffff; border-color:#c8d3e3;}"
        )
        self.start_btn.clicked.connect(self._toggle)
        bottom.addWidget(self.start_btn)
        self.event_label = QLabel("")
        self.event_label.setWordWrap(True)
        self.event_label.setStyleSheet("color:#667085; font-size:11px;")
        bottom.addWidget(self.event_label, 1)
        root.addLayout(bottom)

    def _seg_button(self, text: str) -> QPushButton:
        btn = QPushButton(text)
        btn.setCheckable(True)
        btn.setStyleSheet(
            "QPushButton{background:#ffffff; color:#475467; border:1px solid #d0d7e2;"
            "border-radius:8px; padding:5px 10px; font-size:11.5px; font-weight:700;}"
            "QPushButton:hover{background:#f2f6fb; border-color:#b8c2cf;}"
            "QPushButton:checked{background:#eaf2ff; color:#1d4ed8; border-color:#9dbbf8;}"
            "QPushButton:disabled{color:#98a2b3; background:#edf1f6; border-color:#dbe1e8;}"
        )
        return btn

    def present_near(self, anchor: QWidget | None = None) -> None:
        self._reload_members()
        self._update_start_state()
        self.show()
        self.raise_()
        if anchor is not None and not anchor.isHidden():
            geo = QGuiApplication.primaryScreen().availableGeometry()
            ag = anchor.frameGeometry()
            x = ag.left() - self.width() - 12
            if x < geo.left() + 8:
                x = min(ag.right() + 12, geo.right() - self.width() - 8)
            y = min(max(ag.top(), geo.top() + 8), geo.bottom() - self.height() - 8)
            self.move(x, y)
        self.activateWindow()

    def set_mode(self, mode: str) -> None:
        self._mode = mode

    def closeEvent(self, event) -> None:  # noqa: N802
        # 运行中的小会不因关闭面板而中断；隐藏即可，桌宠状态卡继续提示进度。
        if self._running:
            self.hide()
            event.ignore()
            self.status_changed.emit("running", "小会继续进行中")
            return
        super().closeEvent(event)

    def _apply_template(self, key: str) -> None:
        templates = {
            "review": (
                MODE_DISCUSS,
                "帮我评审这段代码/这个改动：重点看潜在 bug、可维护性、边界情况和是否需要补测试。"
            ),
            "refactor": (
                MODE_DISCUSS,
                "评估是否应该重构这块代码：请讨论收益、风险、范围、替代方案和最小可执行下一步。"
            ),
            "debate": (
                MODE_DISCUSS,
                "围绕这个方案做一次正反讨论：请分别提出支持理由、反对风险，并给出折中结论。"
            ),
            "delegate": (
                MODE_DELEGATE,
                "把这个任务拆成少量可执行步骤并分工完成：请先拆解，再分别产出结果，最后汇总。"
            ),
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

    def _participants(self) -> list[dict]:
        return self._members[:MAX_MINI_MEMBERS]

    def _reload_members(self) -> None:
        self._members = members_store.list_members()
        while self.members_layout.count():
            item = self.members_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self._chips = {}
        for member in self._participants():
            chip = _MiniMemberChip(member)
            self.members_layout.addWidget(chip)
            self._chips[member["id"]] = chip
        self._refresh_member_hint()
        self._refresh_estimate()

    def _refresh_member_hint(self) -> None:
        total = len(self._members)
        selected = len(self._participants())
        min_n = 1 if self._paradigm() == MODE_DELEGATE else 2
        if total <= 0:
            self.member_hint.setText("还没有讨论成员。请先打开完整讨论室添加成员。")
            self.member_hint.setStyleSheet("color:#c23b3b; font-size:11px;")
            return
        extra = "，更多成员可在完整讨论室里选择" if total > selected else ""
        self.member_hint.setText(f"默认使用 {selected} / {total} 个成员，当前模式至少需要 {min_n} 个{extra}。")
        self.member_hint.setStyleSheet(
            "color:#167947; font-size:11px;" if selected >= min_n else "color:#9a6700; font-size:11px;"
        )

    def _estimated_call_range(self) -> tuple[int, int]:
        selected = len(self._participants())
        if self._paradigm() == MODE_DELEGATE:
            steps = self._delegation_steps()
            return 1 + min(steps, max(1, selected)) + 1, 1 + steps + 1
        warmup_turns = min(self._discussion_turns(), max(1, selected))
        extra_turns = max(0, self._discussion_turns() - selected)
        return warmup_turns + (1 if extra_turns else 0) + 1, self._discussion_turns() + extra_turns + 1

    def _refresh_estimate(self) -> None:
        if not hasattr(self, "estimate_label"):
            return
        if self._paradigm() == MODE_DELEGATE:
            detail = f"最多 {self._delegation_steps()} 个子任务"
        else:
            detail = f"最多 {self._discussion_turns()} 轮发言"
        low, high = self._estimated_call_range()
        calls = f"{low} 次" if low == high else f"{low}-{high} 次"
        self.estimate_label.setText(f"{detail} · 约 {calls}模型调用")
        self._update_start_state()

    def _on_mode_changed(self) -> None:
        if self._running:
            return
        self._refresh_member_hint()
        self._refresh_estimate()
        self._update_start_state()

    def _has_enough_members(self) -> bool:
        min_n = 1 if self._paradigm() == MODE_DELEGATE else 2
        return len(self._participants()) >= min_n

    def _update_start_state(self) -> None:
        if not hasattr(self, "start_btn"):
            return
        if self._running:
            self.start_btn.setEnabled(True)
            return
        has_topic = bool(self.topic_input.toPlainText().strip())
        self.start_btn.setEnabled(has_topic and self._has_enough_members())

    def _set_stage(self, stage: str, detail: str = "") -> None:
        labels = {
            "prepare": "准备",
            "running": "进行中",
            "summary": "整理报告",
            "done": "完成",
            "error": "出错",
        }
        self.stage_badge.setText(labels.get(stage, labels["prepare"]))
        badge_tone = {
            "prepare": ("#ffffff", "#667085", "#d0d7e2"),
            "running": ("#eaf2ff", "#1d4ed8", "#9dbbf8"),
            "summary": ("#fff7e6", "#9a6700", "#efd399"),
            "done": ("#edf9f1", "#167947", "#b9e7ca"),
            "error": ("#fff0f0", "#c23b3b", "#f0b8b8"),
        }.get(stage, ("#ffffff", "#667085", "#d0d7e2"))
        bg, fg, border = badge_tone
        self.stage_badge.setStyleSheet(
            f"background:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:10px; padding:3px 9px; font-size:11px; font-weight:800;"
        )
        for key, chip in self.stage_chips.items():
            active = key == stage or (stage == "error" and key == "done")
            chip.setStyleSheet(
                "background:#2563eb; color:#ffffff; border:1px solid #2563eb;"
                "border-radius:8px; padding:4px 8px; font-size:11px; font-weight:800;"
                if active
                else "background:#ffffff; color:#667085; border:1px solid #d0d7e2;"
                "border-radius:8px; padding:4px 8px; font-size:11px;"
            )
        self.stage_detail.setText(detail)

    def _toggle(self) -> None:
        if self._running:
            self._stop()
        else:
            self._start()

    def _start(self) -> None:
        topic = self.topic_input.toPlainText().strip()
        if not topic:
            QMessageBox.information(self, "缺少主题", "先输入要讨论的问题或任务。")
            return
        participants = self._participants()
        min_n = 1 if self._paradigm() == MODE_DELEGATE else 2
        if len(participants) < min_n:
            QMessageBox.information(self, "成员不足", f"当前模式至少需要 {min_n} 个成员。")
            return

        self._cur_topic = topic
        self._latest_summary = ""
        self._current_speaker = ""
        self._current_text = ""
        self._turn_count = 0
        self._last_total_timing = ""
        self.report_card.setVisible(False)
        self.report_body.clear()
        self.note_label.clear()
        for chip in self._chips.values():
            chip.set_state("等待")
        self._set_running(True)
        self._set_stage("running", "等待第一位成员")
        self.current_label.setText("已开始，等待成员发言。")
        self.event_label.setText(("任务：" if self._paradigm() == MODE_DELEGATE else "主题：") + topic)
        self.status_changed.emit("running", "正在开小会")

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
            self._handle = delegation_engine.run_delegation(
                topic,
                participants,
                events,
                max_steps=self._delegation_steps(),
                mode=self._mode,
            )
        else:
            self._handle = discussion_engine.run_discussion(
                topic,
                participants,
                events,
                max_turns=self._discussion_turns(),
                mode=self._mode,
                moderator_provider_id=discussion_engine.get_moderator_provider_id(),
            )

    def _stop(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
        self.start_btn.setText("停止中")
        self.start_btn.setEnabled(False)
        self.current_label.setText("正在停止本次小会。")
        self.status_changed.emit("running", "正在停止小会")

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.start_btn.setText("停止" if running else "开始")
        self.topic_input.setEnabled(not running)
        self.discuss_btn.setEnabled(not running)
        self.delegate_btn.setEnabled(not running)
        self.fast_btn.setEnabled(not running)
        self.deep_btn.setEnabled(not running)
        self._update_start_state()

    def _clip(self, text: str, limit: int = 160) -> str:
        value = " ".join((text or "").split())
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 3)] + "..."

    def _format_seconds(self, seconds: float) -> str:
        if seconds < 1:
            return f"{seconds * 1000:.0f}ms"
        if seconds < 60:
            return f"{seconds:.1f}s"
        minutes = int(seconds // 60)
        rest = seconds - minutes * 60
        return f"{minutes}m {rest:.1f}s"

    def _on_moderator(self, reason: str) -> None:
        self.event_label.setText("主持人：" + self._clip(reason, 90))
        self.status_changed.emit("running", "主持人正在推进讨论")

    def _on_speaker_start(self, member_id: str, name: str) -> None:
        self._turn_count += 1
        self._current_speaker = member_id
        self._current_text = ""
        for mid, chip in self._chips.items():
            if mid == member_id:
                chip.set_state("发言中")
            elif chip.state_label.text() == "发言中":
                chip.set_state("等待")
        self._set_stage("running", f"第 {self._turn_count} 次发言 · {name}")
        self.current_label.setText(f"{name} 正在发言...")
        self.status_changed.emit("running", f"{name} 正在发言")

    def _on_delta(self, member_id: str, text: str) -> None:
        if member_id != self._current_speaker:
            return
        self._current_text += text
        name = ""
        for member in self._participants():
            if member["id"] == member_id:
                name = member.get("name", "")
                break
        self.current_label.setText(f"{name}：{self._clip(self._current_text, 150)}")

    def _on_speaker_done(self, member_id: str, full: str) -> None:
        chip = self._chips.get(member_id)
        if chip is not None:
            chip.set_state("完成")
        text = full or self._current_text
        if text:
            self.current_label.setText(self._clip(text, 180))

    def _on_summary(self, text: str) -> None:
        self._latest_summary = text
        self._set_stage("summary", "报告已生成")
        self.current_label.setText("小会已收敛，报告已整理好。")
        self.report_body.setPlainText(text)
        self.report_card.setVisible(True)
        self.note_label.clear()
        self.status_changed.emit("summary", "结论整理好了")
        self.result_ready.emit(self._cur_topic, text)

    def _on_error(self, msg: str) -> None:
        self._set_stage("error", "运行出错")
        self.current_label.setText("出错：" + self._clip(msg, 180))
        self.event_label.setText("错误：" + self._clip(msg, 100))
        self.status_changed.emit("error", "小会出错")

    def _on_timing(self, label: str, seconds: float) -> None:
        value = self._format_seconds(seconds)
        if label.endswith("总耗时"):
            self._last_total_timing = value
        for chip in self._chips.values():
            name = chip.member.get("name", "")
            if label.startswith(f"{name} "):
                chip.set_state("失败" if "失败" in label else "完成", value)
                break
        self.event_label.setText(f"耗时 · {label} · {value}")

    def _on_finished(self) -> None:
        self._handle = None
        self._set_running(False)
        detail = f"总耗时 {self._last_total_timing}" if self._last_total_timing else "已结束"
        self._set_stage("done", detail)
        if self._latest_summary:
            self.current_label.setText("完成。结论在下方报告卡里。")
            self.result_ready.emit(self._cur_topic, self._latest_summary)
        elif not self.current_label.text().startswith("出错："):
            self.current_label.setText("本次小会已结束。")
            self.status_changed.emit("done", "小会已结束")

    def _copy_report(self) -> None:
        if not self._latest_summary:
            self.note_label.setText("没有可复制的报告。")
            self.note_label.setStyleSheet("color:#c23b3b; font-size:11px;")
            return
        QApplication.clipboard().setText(self._latest_summary)
        self.note_label.setText("已复制。")
        self.note_label.setStyleSheet("color:#167947; font-size:11px;")

    def _save_report(self) -> None:
        if not self._latest_summary:
            self.note_label.setText("没有可保存的报告。")
            self.note_label.setStyleSheet("color:#c23b3b; font-size:11px;")
            return
        try:
            ok = memory.remember_conclusion(self._cur_topic, self._latest_summary)
        except Exception as e:  # noqa: BLE001
            self.note_label.setText(f"保存失败：{e}")
            self.note_label.setStyleSheet("color:#c23b3b; font-size:11px;")
            return
        if ok:
            self.save_btn.setEnabled(False)
            self.note_label.setText("已存入记忆。")
            self.note_label.setStyleSheet("color:#167947; font-size:11px;")
        else:
            self.note_label.setText("未保存，主题或报告为空。")
            self.note_label.setStyleSheet("color:#c23b3b; font-size:11px;")

    def _open_detail_room(self) -> None:
        if self._open_details is None:
            return
        topic = self._cur_topic or self.topic_input.toPlainText().strip()
        self._open_details(topic)

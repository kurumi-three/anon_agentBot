"""桌宠主窗口：透明、无边框、置顶、不在任务栏。

布局（VPet 风格，常驻一体）：
  - 顶部：桌宠立绘（拖动整窗用）。
  - 下方：常驻对话框（深色面板，含滚动历史 + 输入栏）。
  - 对话框底边有拖拽手柄，上下拖动可拉大/拉小对话区高度（连带窗口变高/变矮）。

不弹独立窗口、不需双击展开——对话框一直挂在桌宠下面。
"""
from __future__ import annotations

import random
import time

from PySide6.QtCore import Qt, QPoint, QTimer, QEvent, Signal
from PySide6.QtGui import QGuiApplication, QPainter, QColor, QPen, QCursor
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .chat_panel import ChatPanel
from .config import get_companion_live2d_path, load_app_config
from .pet_sprite import PetSprite

from .log import get_logger

_log = get_logger("window_pet")

WIN_WIDTH_COMPACT = 156
WIN_WIDTH_EXPANDED = 360  # 旧常量,保留给外部引用
# 聊天时整栏宽度:单栏竖排,消息/立绘/输入条共用这个宽度
CHAT_COLUMN_WIDTH = 400
# 输入条宽度:略窄于整栏并右对齐,落在立绘下方
CHAT_FOOTER_WIDTH = 360
# 页脚(状态行 + 胶囊输入条 + 拖拽手柄)的兜底高度,sizeHint 还没算出来时用
_FOOTER_MIN_H = 56
SPRITE_SIZE_COMPACT = 240
SPRITE_SIZE_EXPANDED = 260
BADGE_ROW_H = 30
CHAT_MIN_H = 160
CHAT_DEFAULT_H = 260
CHAT_MAX_H = 600
HANDLE_H = 10
_MIN_VISIBLE_PX = 120  # 往屏幕底外拖时窗口至少留这么多像素可见(约头部高度)

PANEL_BG = "#14141c"  # 仅余留给旧引用;浮动形态下面板本身不再画底


def _safe_comment(text: str) -> str:
    """清洗旁白文本：剥代码块/markdown/URL，截到可接受长度。"""
    import re

    t = re.sub(r"```.*?```", "(略)", str(text or ""), flags=re.S)
    t = re.sub(r"`[^`]*`", "", t)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[*#>|_~\-]{2,}|^[-*+]\s+", "", t, flags=re.M)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:200]


class _ResizeHandle(QWidget):
    """对话框底部拖拽手柄：上下拖动改变对话区高度。"""

    def __init__(self, on_drag) -> None:
        super().__init__()
        self._on_drag = on_drag  # callback(delta_y: int)
        self._last_y: int | None = None
        self.setFixedHeight(HANDLE_H)
        self.setCursor(QCursor(Qt.CursorShape.SizeVerCursor))
        self.setStyleSheet("background:transparent;")

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(255, 255, 255, 70)))
        # 中间画一道短横线提示可拖
        cx = self.width() // 2
        y = self.height() // 2
        p.drawLine(cx - 14, y, cx + 14, y)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._last_y = event.globalPosition().toPoint().y()
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._last_y is None:
            return
        y = event.globalPosition().toPoint().y()
        delta = y - self._last_y
        self._last_y = y
        self._on_drag(delta)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        self._last_y = None
        event.accept()


class _MeetingNotice(QWidget):
    """桌宠旁边的委托状态浮层。运行中显示进度，完成后显示结果摘要。"""

    open_requested = Signal()

    def __init__(self) -> None:
        super().__init__(None)
        self._summary = ""
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedWidth(312)
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(0)

        card = QWidget()
        card.setObjectName("meetingNotice")
        card.setStyleSheet(
            "QWidget#meetingNotice{background:#1b1a2a; border:1px solid #815472;"
            "border-radius:10px;}"
            "QWidget{font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI';}"
            "QPushButton{background:#17131f; color:#cfc6d6; border:1px solid #3b304a;"
            "border-radius:8px; padding:5px 9px; font-size:11.5px;}"
            "QPushButton:hover{background:#211b2a; border-color:#d06fa9; color:#f8edf6;}"
        )
        outer.addWidget(card)

        root = QVBoxLayout(card)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.title_label = QLabel("目标状态")
        self.title_label.setStyleSheet("color:#f8edf6; font-size:13px; font-weight:800;")
        header.addWidget(self.title_label, 1)
        self.stage_label = QLabel("")
        self.stage_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.stage_label)
        close_btn = QPushButton("×")
        close_btn.setFixedSize(26, 24)
        close_btn.clicked.connect(self.hide)
        header.addWidget(close_btn)
        root.addLayout(header)

        self.body_label = QLabel("")
        self.body_label.setWordWrap(True)
        self.body_label.setStyleSheet("color:#d8d0df; font-size:12px; line-height:150%;")
        root.addWidget(self.body_label)

        self.actions = QWidget()
        actions_l = QHBoxLayout(self.actions)
        actions_l.setContentsMargins(0, 0, 0, 0)
        actions_l.setSpacing(7)
        self.open_btn = QPushButton("打开画布")
        self.open_btn.clicked.connect(self.open_requested.emit)
        self.copy_btn = QPushButton("复制结论")
        self.copy_btn.clicked.connect(self._copy_summary)
        actions_l.addWidget(self.open_btn)
        actions_l.addWidget(self.copy_btn)
        actions_l.addStretch(1)
        root.addWidget(self.actions)

    def show_status(self, stage: str, message: str, *, summary: str = "") -> None:
        self._summary = summary
        is_result = bool(summary)
        titles = {
            "running": "委托进行中",
            "summary": "结果已生成",
            "done": "委托完成",
            "error": "委托出错",
        }
        self.title_label.setText(titles.get(stage, "目标状态"))
        self.body_label.setText(self._clip(summary, 180) if is_result else message)
        self.actions.setVisible(is_result)

        tones = {
            "running": ("#2b1a34", "#ffc5e4", "#d06fa9"),
            "summary": ("#2b1a34", "#ffc5e4", "#d06fa9"),
            "done": ("#edf9f1", "#167947", "#b9e7ca"),
            "error": ("#fff0f0", "#c23b3b", "#f0b8b8"),
        }
        bg, fg, border = tones.get(stage, ("#ffffff", "#667085", "#d0d7e2"))
        self.stage_label.setText({"running": "进行中", "summary": "报告", "done": "完成", "error": "错误"}.get(stage, "状态"))
        self.stage_label.setStyleSheet(
            f"background:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:9px; padding:2px 8px; font-size:11px; font-weight:800;"
        )
        self.adjustSize()

    def anchor_to(self, anchor: QWidget) -> None:
        geo = QGuiApplication.primaryScreen().availableGeometry()
        ag = anchor.frameGeometry()
        x = ag.left() - self.width() - 12
        if x < geo.left() + 8:
            x = min(ag.right() + 12, geo.right() - self.width() - 8)
        y = min(max(ag.top() + 10, geo.top() + 8), geo.bottom() - self.height() - 8)
        self.move(x, y)

    def _copy_summary(self) -> None:
        if self._summary:
            QApplication.clipboard().setText(self._summary)

    def _clip(self, text: str, limit: int) -> str:
        value = " ".join((text or "").split())
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 3)] + "..."


class PetWindow(QWidget):
    meeting_requested = Signal()
    tts_preview_state = Signal(str, str, str)

    def __init__(self, mode: str = "default") -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._mode = "default"
        self._chat_h = CHAT_DEFAULT_H
        self._chat_visible = False
        self._drag_offset: QPoint | None = None
        self._drag_last_x: int | None = None
        self._drag_was_moved = False
        self._last_surface_commit_at = 0.0
        # 用户点「显示桌宠」后为 True：反作弊命中时暂不自动隐藏，避免「显示了又没了」
        self._force_visible = False
        self._voice = None  # VoicePlayer 懒加载;False = 初始化失败不再试
        self._restore_animation_timer = QTimer(self)
        self._restore_animation_timer.setSingleShot(True)
        self._restore_animation_timer.timeout.connect(self._restore_default_animation)
        self._idle_animation_timer = QTimer(self)
        self._idle_animation_timer.setSingleShot(True)
        self._idle_animation_timer.timeout.connect(self._on_idle_animation_timeout)
        self._meeting_notice = _MeetingNotice()
        self._meeting_notice.open_requested.connect(self.meeting_requested.emit)
        # 移动停止后强制整窗重新提交(见 moveEvent)。用**可重启**的单次定时器:
        # 拖动过程中每来一个 move 事件就把它往后推,所以只在拖停之后触发一次。
        # 不能在拖动过程中反复触发——那个提交手段是改 1 像素尺寸,拖动时每秒
        # 抖十几次,肉眼看得出来在抽搐。
        self._surface_refresh_timer = QTimer(self)
        self._surface_refresh_timer.setSingleShot(True)
        self._surface_refresh_timer.setInterval(140)
        self._surface_refresh_timer.timeout.connect(self._force_surface_commit)
        self._build_ui()
        self._apply_heights()
        self._place_bottom_right()
        self._schedule_idle_animation()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)

        # —— 立绘区（拖动整窗）——
        self._sprite_host = QWidget()
        self._sprite_host.setStyleSheet("background:transparent;")
        sprite_grid = QGridLayout(self._sprite_host)
        sprite_grid.setContentsMargins(8, 0, 8, 0)
        sprite_grid.setVerticalSpacing(0)
        sprite_grid.setRowMinimumHeight(0, BADGE_ROW_H)

        self.badge = QLabel("PersonAI")
        self.badge.setVisible(False)
        self.badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.badge.setStyleSheet(
            "background:#12141c;"
            "border:1px solid #3a3a46; border-radius:13px;"
            "padding:3px 10px; font-size:11.5px; color:#f7f8fb;"
        )
        sprite_grid.addWidget(
            self.badge,
            0,
            0,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        )

        self.sprite = self._make_sprite(SPRITE_SIZE_COMPACT)
        sprite_grid.addWidget(
            self.sprite,
            1,
            0,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
        )
        self._sprite_host.installEventFilter(self)
        self.sprite.installEventFilter(self)

        # —— 聊天面板（常驻，构造后把它的两块分开摆）——
        self.chat = ChatPanel(self._mode)
        self.chat.animation_requested.connect(self._play_chat_animation)
        # 立绘支持情绪表情时才让 LLM 输出情绪标记(Live2DPet 有 set_emotion,Doro 没有)
        self.chat.set_emotion_enabled(hasattr(self.sprite, "set_emotion"))
        self.chat.emotion_detected.connect(self._on_chat_emotion)
        self.chat.reply_finished.connect(self._on_reply_finished)
        self.chat.voice_recording_started.connect(self._on_voice_recording_started)
        # 工具确认问题走 pet_comment：force=True 保证 voiceEnabled 关着也念得出来
        self.chat.confirm_speech_requested.connect(self.pet_comment)

        # —— 单栏竖排：消息在上 → 立绘在中 → 输入条在底 ——
        # 参考图就是这个结构:消息从上往下流,立绘蹲在底部,输入条钉在最下面。
        # 立绘**右对齐**:桌宠锚在屏幕右下角,右对齐才能让它在开合聊天时
        # 待在原地不动;左对齐会让它一开聊天就往左跳。
        self._msg_area = self.chat.messages_area
        self._msg_area.setVisible(False)
        outer.addWidget(self._msg_area, 1)
        outer.addWidget(self._sprite_host, 0, Qt.AlignmentFlag.AlignRight)

        # —— 页脚：状态 + 胶囊输入条 + 拖拽手柄，横跨整宽 ——
        self._panel = QWidget()
        self._panel.setObjectName("chatpanel")
        self._panel.setVisible(False)
        # 浮动气泡形态:页脚本身不画底、不画框。可读性靠各控件自己的底色,
        # 不靠一个盖住桌宠的大深色盒子。
        self._panel.setStyleSheet(
            "QWidget#chatpanel{background:transparent; border:none;}"
        )
        panel_layout = QVBoxLayout(self._panel)
        panel_layout.setContentsMargins(2, 0, 2, 0)
        panel_layout.setSpacing(4)
        panel_layout.addWidget(self.chat.footer)

        # 底部拖拽手柄
        self.handle = _ResizeHandle(self._on_handle_drag)
        panel_layout.addWidget(self.handle)

        # 页脚不横跨整宽:收窄靠右,正好落在立绘下方(参考 Nori 的摆法)
        self._panel.setFixedWidth(CHAT_FOOTER_WIDTH)
        outer.addWidget(self._panel, 0, Qt.AlignmentFlag.AlignRight)

    def _make_sprite(self, size: int):
        """按配置选立绘：配了有效 Live2D 模型→Live2DPet，否则/失败→Doro 立绘。

        Live2DPet 与 PetSprite 接口一致（set_animation / setFixedDisplaySize / 拖动回调），
        故 window_pet 其余代码无需区分两者。任何异常或模型没真正加载上 → 回退 PetSprite。
        """
        args = (size, self._drag_window, self.toggle_chat, self._show_pet_menu)
        model_path = get_companion_live2d_path()
        if model_path:
            try:
                from .live2d_pet import Live2DPet

                pet = Live2DPet(model_path, *args)
                if pet.loaded:
                    return pet
            except Exception as e:  # noqa: BLE001
                _log.warning(f"立绘构建失败，回退 Doro：{e}")
        return PetSprite(*args)

    def _on_chat_emotion(self, emotion: str) -> None:
        set_emotion = getattr(self.sprite, "set_emotion", None)
        if callable(set_emotion):
            set_emotion(emotion)

    def _ensure_voice_player(self):
        """懒加载唯一播放器；聊天朗读和设置试听必须共用这条口型链路。"""
        if self._voice is None:
            try:
                from .voice import VoicePlayer

                self._voice = VoicePlayer(self)
                mouth = getattr(self.sprite, "set_mouth_level", None)
                if callable(mouth):
                    self._voice.mouth_level.connect(mouth)
                # 朗读开始/结束交给 chat 决定监听策略:KWS 可用时保持带门
                # 监听(喊唤醒词可打断朗读),不可用时退回暂停麦克风
                self._voice.started.connect(
                    lambda: self.chat.on_tts_state(True)
                )
                self._voice.finished.connect(
                    lambda: self.chat.on_tts_state(False)
                )
                self._voice.request_started.connect(
                    self._on_tts_preview_started
                )
                self._voice.request_finished.connect(
                    self._on_tts_preview_finished
                )
                self._voice.request_failed.connect(
                    self._on_tts_preview_failed
                )
            except Exception as e:  # noqa: BLE001
                _log.warning(f"语音不可用: {e}")
                self._voice = False  # 标记失败,不再重试
        return self._voice if self._voice else None

    def _on_reply_finished(self, text: str) -> None:
        """回复完成 → TTS 朗读 + 口型同步(懒加载;不支持口型的立绘只出声)。"""
        voice = self._ensure_voice_player()
        if voice:
            voice.speak(text)

    def pet_comment(self, text: str) -> None:
        """旁白式念一句（桌宠自动游玩时的吐槽/选项旁白）。

        不走聊天气泡、不触发模型往返——桌宠本来就会说话，直接 TTS 念出来
        配口型即可。带图/长文本在此前已被 GalCommentaryAgent 截短。
        """
        value = (_safe_comment(text) or "").strip()
        if not value:
            return
        voice = self._ensure_voice_player()
        if voice:
            voice.speak(value, force=True)

    def preview_voice(
        self,
        request_id: str,
        text: str,
        config: dict,
    ) -> None:
        """用设置页的临时配置试听，并把状态返回设置中心。"""
        voice = self._ensure_voice_player()
        if voice is None:
            self.tts_preview_state.emit(
                request_id,
                "failed",
                "桌宠语音播放器初始化失败。",
            )
            return
        self.tts_preview_state.emit(
            request_id,
            "synthesizing",
            "正在生成试听语音...",
        )
        voice.speak(
            text,
            config=config,
            request_id=request_id,
            force=True,
        )

    def cancel_voice_preview(self, request_id: str) -> None:
        voice = self._voice if self._voice else None
        if voice is not None and voice.stop_request(request_id):
            return
        self.tts_preview_state.emit(
            request_id,
            "cancelled",
            "试听已经结束。",
        )

    def _on_tts_preview_started(self, request_id: str) -> None:
        self.tts_preview_state.emit(
            request_id,
            "playing",
            "正在播放，桌宠口型已同步。",
        )

    def _on_tts_preview_finished(self, request_id: str) -> None:
        self.tts_preview_state.emit(
            request_id,
            "completed",
            "试听完成，当前音色可以使用。",
        )

    def _on_tts_preview_failed(self, request_id: str, error: str) -> None:
        state = "cancelled" if "停止" in error else "failed"
        self.tts_preview_state.emit(request_id, state, error)

    def _on_voice_recording_started(self) -> None:
        """开始听用户说话前停止桌宠朗读，避免扬声器声音被录回去。"""
        if self._voice and hasattr(self._voice, "stop"):
            self._voice.stop()

    def eventFilter(self, watched, event) -> bool:
        if watched in {self._sprite_host, self.sprite}:
            if event.type() == QEvent.Type.Enter:
                self.badge.setVisible(True)
                self._on_pet_hover_enter()
            elif event.type() == QEvent.Type.Leave:
                QTimer.singleShot(80, self._hide_badge_if_not_hovered)
        return super().eventFilter(watched, event)

    def _hide_badge_if_not_hovered(self) -> None:
        if not self._sprite_host.underMouse() and not self.sprite.underMouse():
            self.badge.setVisible(False)
            self._on_pet_hover_leave()

    def _on_pet_hover_enter(self) -> None:
        if self._drag_offset is None and not self._chat_visible:
            self._play_temporary_animation("waving", 900)

    def _on_pet_hover_leave(self) -> None:
        if self._drag_offset is None and not self._chat_visible:
            self._play_temporary_animation("shy", 800)

    def _apply_heights(self) -> None:
        self._update_sprite_size()
        # 立绘区高度跟随立绘实际高度（Live2D 全身模型是竖长比例，不能固定死）
        host_h = BADGE_ROW_H + self.sprite.height()
        self._sprite_host.setFixedHeight(host_h)
        self._msg_area.setVisible(self._chat_visible)
        self._panel.setVisible(self._chat_visible)

        if not self._chat_visible:
            width = max(WIN_WIDTH_COMPACT, self.sprite.width() + 16)
            self.setFixedSize(width, host_h)
            return

        # 单栏竖排:整栏同宽,消息区高度由拖拽手柄控制
        self._msg_area.setFixedHeight(self._chat_h)
        self._msg_area.setFixedWidth(CHAT_COLUMN_WIDTH - 4)
        footer_h = max(self._panel.sizeHint().height(), _FOOTER_MIN_H)
        width = max(CHAT_COLUMN_WIDTH, self.sprite.width() + 16)
        self.setFixedSize(width, self._chat_h + 6 + host_h + 4 + footer_h)

    def _on_handle_drag(self, delta: int) -> None:
        # 锚定底边：向下拖手柄 → 对话框变高；窗口顶部上移保持底边不动
        geo = self.geometry()
        bottom = geo.bottom()
        new_h = max(CHAT_MIN_H, min(CHAT_MAX_H, self._chat_h + delta))
        if new_h == self._chat_h:
            return
        self._chat_h = new_h
        self._apply_heights()
        self.move(self.x(), bottom - self.height() + 1)
        self._clamp_to_screen()

    def _place_bottom_right(self) -> None:
        geo = QGuiApplication.primaryScreen().availableGeometry()
        self.move(
            geo.right() - self.width() - 40,
            geo.bottom() - self.height() - 40,
        )
        self._anchor_meeting_notice()

    def _clamp_to_screen(self) -> None:
        # 顶部/左右不许拖丢;底部放开——允许把立绘下半身拖出屏幕
        # (腿沉到任务栏后面只露上半身),但至少留 _MIN_VISIBLE_PX 可见。
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()
        full = screen.geometry()
        x = min(max(self.x(), avail.left()), avail.right() - self.width())
        y = min(max(self.y(), avail.top()), full.bottom() - _MIN_VISIBLE_PX)
        self.move(x, y)
        self._anchor_meeting_notice()

    def is_mostly_offscreen(self) -> bool:
        """窗口与可用桌面的交集面积是否过小（拖丢/多屏切换后常见）。"""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return False
        inter = self.geometry().intersected(screen.availableGeometry())
        if inter.isEmpty():
            return True
        area = inter.width() * inter.height()
        mine = max(1, self.width() * self.height())
        return area < max(_MIN_VISIBLE_PX * _MIN_VISIBLE_PX, mine // 4)

    def ensure_visible(self) -> None:
        """托盘「显示桌宠」/双击托盘：强制可见并回到可点区域。

        解决：连续拖动后整窗出屏、只 show() 仍看不见；以及用户主动显示时
        覆盖反作弊的自动隐藏（直到用户再点隐藏或反作弊解除后重新命中）。
        """
        self._force_visible = True
        if self.isHidden():
            self.show()
        if self.is_mostly_offscreen():
            self._place_bottom_right()
        else:
            self._clamp_to_screen()
        self.raise_()
        self.activateWindow()
        self._refresh_visible_layout()

    def request_hide(self) -> None:
        """用户主动隐藏：清掉 force_visible，允许反作弊继续管理。"""
        self._force_visible = False
        self.hide()

    def set_mode(self, mode: str) -> None:
        self._mode = "default"
        self._update_sprite_size()
        self.chat.set_mode("default")
        self._play_temporary_animation("cheerful", 1000)

    def _sprite_crops(self) -> tuple[float, float]:
        """(不聊天时的裁剪, 聊天时的裁剪)。

        聊天值缺省时沿用不聊天的值 —— 不配 companionChatBottomCrop 就完全
        维持原样,不同模型的合适半身比例差别很大,不能给个全局默认值乱切。
        """
        try:
            cfg = load_app_config()
        except Exception:  # noqa: BLE001
            return 0.0, 0.0

        def _num(key: str, fallback: float) -> float:
            try:
                raw = cfg.get(key)
                return fallback if raw is None else float(raw)
            except (TypeError, ValueError):
                return fallback

        rest = _num("companionBottomCrop", 0.0)
        return rest, _num("companionChatBottomCrop", rest)

    def _update_sprite_size(self) -> None:
        # 聊天时切半身像、收起时回全身。Doro 立绘没有这个能力,探测后再调。
        target_size = (
            SPRITE_SIZE_COMPACT if not self._chat_visible else SPRITE_SIZE_EXPANDED
        )
        set_crop = getattr(self.sprite, "set_bottom_crop", None)
        if callable(set_crop):
            rest_crop, chat_crop = self._sprite_crops()
            target_crop = chat_crop if self._chat_visible else rest_crop
            set_state = getattr(self.sprite, "set_display_state", None)
            if callable(set_state):
                try:
                    set_state(target_size, target_crop)
                    return
                except Exception as e:  # noqa: BLE001 — 裁剪失败不该影响聊天开合
                    _log.warning(f"切换立绘显示状态失败：{e}")
            try:
                set_crop(target_crop)
            except Exception as e:  # noqa: BLE001 — 裁剪失败不该影响聊天开合
                _log.warning(f"切换立绘裁剪失败：{e}")
        if not self._chat_visible:
            self.sprite.setFixedDisplaySize(SPRITE_SIZE_COMPACT)
            return
        self.sprite.setFixedDisplaySize(SPRITE_SIZE_EXPANDED)

    def _default_animation(self) -> str:
        return "idle"

    def _restore_default_animation(self) -> None:
        if self._drag_offset is None:
            self.sprite.set_animation(self._default_animation())

    def _play_temporary_animation(self, animation: str, duration_ms: int = 1400) -> None:
        self._restore_animation_timer.stop()
        self.sprite.set_animation(animation)
        self._restore_animation_timer.start(duration_ms)

    def _schedule_idle_animation(self) -> None:
        self._idle_animation_timer.start(random.randint(9000, 16000))

    def _on_idle_animation_timeout(self) -> None:
        if self.isVisible() and self._drag_offset is None:
            animation = random.choice(("waving", "cheerful"))
            self._play_temporary_animation(animation, random.randint(900, 1500))
        self._schedule_idle_animation()

    def _play_chat_animation(self, animation: str) -> None:
        self._restore_animation_timer.stop()
        self.sprite.set_animation(animation)
        if animation in {"cheerful", "serious"}:
            self._restore_animation_timer.start(1400)

    def show_meeting_status(self, stage: str, message: str) -> None:
        self._meeting_notice.show_status(stage, message)
        self._meeting_notice.anchor_to(self)
        self._meeting_notice.show()
        self._meeting_notice.raise_()
        if stage == "running":
            self.sprite.set_animation("serious")
        elif stage == "done":
            self._play_temporary_animation("cheerful", 1600)
        elif stage == "error":
            self._play_temporary_animation("shy", 1400)

    def show_meeting_result(self, topic: str, summary: str) -> None:
        self._meeting_notice.show_status("done", "委托完成", summary=summary)
        self._meeting_notice.anchor_to(self)
        self._meeting_notice.show()
        self._meeting_notice.raise_()
        self._play_temporary_animation("cheerful", 1800)

    def _anchor_meeting_notice(self) -> None:
        if hasattr(self, "_meeting_notice") and self._meeting_notice.isVisible():
            self._meeting_notice.anchor_to(self)

    def _show_pet_menu(self, global_pos) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu{background:#151720; color:#f7f8fb; border:1px solid #343846;"
            "border-radius:8px; padding:5px;}"
            "QMenu::item{padding:6px 18px 6px 12px; border-radius:5px;}"
            "QMenu::item:selected{background:#2a3040;}"
            "QMenu::separator{height:1px; background:#323642; margin:5px 4px;}"
        )
        act_chat = menu.addAction("收起聊天" if self._chat_visible else "打开聊天")
        act_chat.triggered.connect(self.toggle_chat)

        menu.addSeparator()
        act_meeting = menu.addAction("打开桌宠空间")
        act_meeting.triggered.connect(self.meeting_requested.emit)

        menu.addSeparator()
        act_reset = menu.addAction("回到右下角")
        act_reset.triggered.connect(self._place_bottom_right)
        act_hide = menu.addAction("隐藏桌宠")
        act_hide.triggered.connect(self.request_hide)

        menu.addSeparator()
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(lambda: QApplication.instance().quit())
        menu.exec(global_pos)

    def focus_chat(self) -> None:
        self.set_chat_visible(True)
        self.chat.focus_input()

    def toggle_chat(self) -> None:
        self.set_chat_visible(not self._chat_visible)

    def set_chat_visible(self, visible: bool) -> None:
        if self._chat_visible == visible:
            return
        geo = self.geometry()
        bottom = geo.bottom()
        right = geo.right()
        self._chat_visible = visible
        self._apply_heights()
        self.move(right - self.width() + 1, bottom - self.height() + 1)
        self._clamp_to_screen()
        self._refresh_visible_layout()
        if visible:
            self._play_temporary_animation("waving", 900)
        else:
            self._play_temporary_animation("shy", 900)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh_visible_layout()
        QTimer.singleShot(0, self._refresh_visible_layout)

    def moveEvent(self, event) -> None:  # noqa: N802
        """移动之后必须强制整窗重新提交,否则画面从此定格。

        实测(截屏比对):移动窗口一次之后,应用仍在正常画帧(16 张截图期间
        画了 75 帧),但屏幕上 16 张截图只有 1 张不同 —— 画了却提交不到屏幕,
        而且不会自己恢复。桌宠是 Frameless + Tool + WA_TranslucentBackground,
        在 Windows 上走分层窗口;移动之后 Qt 的局部刷新就不再落到屏幕上,
        只有整窗强制重新提交(或尺寸变化)才能恢复。

        「切回全身再切回来就好了」正是因为那条路会改尺寸;而移动没有任何
        地方触发重新提交,所以拖一下桌宠就再也不动了。

        每来一个 move 事件就重启定时器 —— 拖动过程中一次都不提交,拖停
        140ms 之后才提交一次。提交手段是改 1 像素尺寸,拖动时反复做会让
        桌宠看起来在抽搐。
        """
        super().moveEvent(event)
        self._surface_refresh_timer.start()  # 重启:拖停才触发

    def _force_surface_commit(self) -> None:
        """强制分层窗口重新提交整个表面。

        实测排除过的手段(都无效):
          - 子控件 update()   - 整窗 repaint()   - 只改**窗口**尺寸 1 像素

        最后一条尤其关键:用户机器上的日志显示,只改窗口尺寸时修复连续失败
        9 次(每 2 秒一次,画面始终不恢复),而且故障只在半身态出现——那时
        立绘只是窗口中间的一小块,改窗口高度并不会让立绘那块的合成表面重建。

        用户的手动绕法「切回全身再切回来」之所以每次都灵,是因为它改的是
        **立绘自己的尺寸**(240x426 ↔ 260x152)。所以这里两个一起动。

        恢复走 _apply_heights() 重算,而不是记住旧值:中途若发生开合或裁剪
        变化,把记住的旧值写回去会直接破坏布局。
        """
        if not self.isVisible():
            return
        # Geometry changes can generate several move/resize events in one
        # layout pass. Debounce the expensive native layered-surface rebuild;
        # without this guard the repair can trigger itself repeatedly.
        now = time.monotonic()
        if now - self._last_surface_commit_at < 1.0:
            return
        self._last_surface_commit_at = now
        try:
            sprite = self.sprite
            sprite.setFixedSize(sprite.width(), max(1, sprite.height() + 1))
            self.setFixedSize(self.width(), self.height() + 1)
        except Exception as e:  # noqa: BLE001 — 提交失败不该影响使用
            _log.warning(f"整窗重新提交失败：{e}")
            return
        QTimer.singleShot(0, self._restore_after_nudge)

    def _restore_after_nudge(self) -> None:
        """把撑大的 1 像素还回去。用 _apply_heights 重算,不用记住的旧值。"""
        try:
            self._apply_heights()
        except Exception as e:  # noqa: BLE001
            _log.warning(f"恢复尺寸失败：{e}")
            return
        refresh = getattr(self.sprite, "_refresh_composited_surface", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:  # noqa: BLE001
                pass
        self._force_native_surface_commit()

    def _force_native_surface_commit(self) -> None:
        """Rebuild a Windows layered surface after a move/resize.

        Frameless translucent QWidget windows use WS_EX_LAYERED. On some
        Windows/DPI combinations Qt keeps presenting the old backing surface
        after a move even though paintEvent continues to run. Toggling the
        layered bit and issuing SWP_FRAMECHANGED/RedrawWindow is the native
        equivalent of recreating that surface. All calls are best-effort and
        are skipped outside Windows so tests and other platforms are unchanged.
        """
        import sys

        if sys.platform != "win32":
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = int(self.winId())
            if not hwnd:
                return

            get_style = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_style = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            exstyle = int(get_style(hwnd, -20))
            layered = 0x00080000  # WS_EX_LAYERED
            # Clearing and restoring WS_EX_LAYERED discards the stale DWM
            # surface. Do not touch any unrelated extended window styles.
            if exstyle & layered:
                set_style(hwnd, -20, exstyle & ~layered)
                set_style(hwnd, -20, exstyle | layered)

            swp_flags = (
                0x0001  # SWP_NOSIZE
                | 0x0002  # SWP_NOMOVE
                | 0x0004  # SWP_NOZORDER
                | 0x0010  # SWP_NOACTIVATE
                | 0x0020  # SWP_FRAMECHANGED
            )
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, swp_flags)
            redraw_flags = (
                0x0001  # RDW_INVALIDATE
                | 0x0004  # RDW_ERASE
                | 0x0080  # RDW_ALLCHILDREN
                | 0x0400  # RDW_FRAME
            )
            user32.RedrawWindow(hwnd, None, None, redraw_flags)
            count = int(getattr(self, "_native_surface_refreshes", 0)) + 1
            self._native_surface_refreshes = count
            if count <= 10 or count % 20 == 0:
                _log.info("Windows 分层表面已重建(第 %d 次, hwnd=%s)", count, hwnd)
        except Exception as exc:  # noqa: BLE001
            _log.debug("Windows layered surface refresh failed: %s", exc)

    def hideEvent(self, event) -> None:
        if hasattr(self, "_meeting_notice"):
            self._meeting_notice.hide()
        super().hideEvent(event)

    def _refresh_visible_layout(self) -> None:
        self._apply_heights()
        if self.layout() is not None:
            self.layout().activate()
        self._msg_area.setVisible(self._chat_visible)
        self._panel.setVisible(self._chat_visible)
        self._panel.update()
        self.chat.update()
        self.update()
        self.repaint()

    # —— 拖动整窗：由立绘区回调驱动（落在子控件上的事件传不到父窗口）——

    def _drag_window(self, global_pos, pressed: bool | None) -> None:
        if pressed is True:
            self._drag_offset = global_pos - self.frameGeometry().topLeft()
            self._drag_last_x = global_pos.x()
            self._drag_was_moved = False
            self._restore_animation_timer.stop()
            self.sprite.set_animation(self._default_animation())
            return

        if pressed is None:
            self._drag_offset = None
            self._drag_last_x = None
            # 松手时若几乎出屏（连点/甩动），复位右下角；否则只夹紧边界
            if self.is_mostly_offscreen():
                self._place_bottom_right()
            else:
                self._clamp_to_screen()
            self._drag_was_moved = False
            self.sprite.set_animation(self._default_animation())
            try:
                self.releaseMouse()
            except Exception:  # noqa: BLE001
                pass
            # Queue the layered-surface rebuild immediately after the mouse
            # release. moveEvent also schedules the coalesced 140 ms fallback,
            # but posting a zero-delay pass closes the window where a moved
            # translucent surface can remain stale for the next frame.
            QTimer.singleShot(0, self._force_surface_commit)
            return

        if self._drag_offset is not None:
            if self._drag_last_x is not None:
                dx = global_pos.x() - self._drag_last_x
                if abs(dx) > 1 or global_pos.y() != self.y():
                    self._drag_was_moved = True
            self._drag_last_x = global_pos.x()
            self.move(global_pos - self._drag_offset)
            self._anchor_meeting_notice()

"""桌宠主窗口：透明、无边框、置顶、不在任务栏。

布局（VPet 风格，常驻一体）：
  - 顶部：桌宠立绘（拖动整窗用）。
  - 下方：常驻对话框（深色面板，含滚动历史 + 输入栏）。
  - 对话框底边有拖拽手柄，上下拖动可拉大/拉小对话区高度（连带窗口变高/变矮）。

不弹独立窗口、不需双击展开——对话框一直挂在桌宠下面。
"""
from __future__ import annotations

import random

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

from personai.common import event_bus
from personai.common.companion_control import (
    COMPANION_COMMAND_EVENT,
    clear_companion_capabilities,
    publish_companion_capabilities,
)
from personai.common.storage import serialized_app_config
from personai.common.settings_store import save_app_config
from personai.desktop.chat_panel import ChatPanel
from personai.config import get_companion_live2d_path, is_companion_live2d_enabled, load_app_config
from personai.desktop.menu_style import (
    assistant_display_name,
    create_styled_menu,
    current_palette,
)
from personai.desktop.pet_placeholder import PetPlaceholder
from .drag_gesture import ABORT_EVENTS, end_drag, left_button_down

from personai.common.log import get_logger

_log = get_logger("window_pet")

WIN_WIDTH_COMPACT = 156
WIN_WIDTH_EXPANDED = 360  # 旧常量,保留给外部引用
# 聊天时整栏宽度:单栏竖排,消息/立绘/输入条共用这个宽度
CHAT_COLUMN_WIDTH = 360
# 消息区和输入条共用同一列宽，避免左边缘错开。
CHAT_FOOTER_WIDTH = CHAT_COLUMN_WIDTH
# 页脚(状态行 + 胶囊输入条 + 拖拽手柄)的兜底高度,sizeHint 还没算出来时用
_FOOTER_MIN_H = 56
SPRITE_SIZE_COMPACT = 240
SPRITE_SIZE_EXPANDED = 260
BADGE_ROW_H = 0
MIN_COMPANION_SCALE = 0.65
MAX_COMPANION_SCALE = 1.60
SCALE_WHEEL_STEP = 0.08
HALF_BODY_DOCK_CROP = 0.42
CHAT_MIN_H = 140
# 输入条与立绘之间那道缝(消息区与立绘之间不再留缝,靠立绘顶部透明留白)
_STACK_GAP = 6
# 默认只露出最近约两段对话；历史仍保留在滚动区，可用滚轮向上查看。
# 用户可以继续拖动底部手柄临时扩大可视区域。
CHAT_DEFAULT_H = 170
CHAT_MAX_H = 600
HANDLE_H = 10
# 自适应高度最多占屏高的多少（超过就滚动，不把桌面挤没）
_AUTO_HEIGHT_SCREEN_RATIO = 0.40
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
        if not event.buttons() & Qt.MouseButton.LeftButton or not left_button_down():
            self._last_y = None
            event.accept()
            return
        y = event.globalPosition().toPoint().y()
        delta = y - self._last_y
        self._last_y = y
        self._on_drag(delta)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._last_y = None
        event.accept()

    def event(self, event):
        if event.type() in ABORT_EVENTS:
            self._last_y = None
            if QWidget.mouseGrabber() is self:
                self.releaseMouse()
        return super().event(event)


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

        self._card = QWidget()
        self._card.setObjectName("meetingNotice")
        outer.addWidget(self._card)

        root = QVBoxLayout(self._card)
        root.setContentsMargins(14, 12, 14, 13)
        root.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.title_label = QLabel("任务状态")
        header.addWidget(self.title_label, 1)
        self.stage_label = QLabel("")
        self.stage_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.stage_label)
        self.close_btn = QPushButton("×")
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.clicked.connect(self.hide)
        header.addWidget(self.close_btn)
        root.addLayout(header)

        self.body_label = QLabel("")
        self.body_label.setWordWrap(True)
        root.addWidget(self.body_label)

        self.actions = QWidget()
        actions_l = QHBoxLayout(self.actions)
        actions_l.setContentsMargins(0, 2, 0, 0)
        actions_l.setSpacing(8)
        self.open_btn = QPushButton("打开工作台")
        self.open_btn.clicked.connect(self.open_requested.emit)
        self.copy_btn = QPushButton("复制结果")
        self.copy_btn.clicked.connect(self._copy_summary)
        actions_l.addWidget(self.open_btn)
        actions_l.addWidget(self.copy_btn)
        actions_l.addStretch(1)
        root.addWidget(self.actions)
        self._apply_card_theme()

    def _apply_card_theme(self) -> None:
        pal = current_palette()
        self._card.setStyleSheet(
            f"QWidget#meetingNotice{{background:{pal['bg']}; border:1px solid {pal['border']};"
            "border-radius:14px;}"
            "QWidget{font-family:'Segoe UI Variable Text','Microsoft YaHei UI','Microsoft YaHei',sans-serif;}"
            f"QPushButton{{background:{pal['bg_soft']}; color:{pal['ink']}; border:1px solid {pal['border']};"
            "border-radius:13px; padding:4px 12px; font-size:11.5px; font-weight:500;}}"
            f"QPushButton:hover{{background:{pal['hover']}; border-color:{pal['brand']};}}"
        )
        self.title_label.setStyleSheet(f"color:{pal['ink']}; font-size:13px; font-weight:700; border:none;")
        self.body_label.setStyleSheet(f"color:{pal['muted']}; font-size:12px; line-height:150%; border:none;")
        self.close_btn.setStyleSheet(
            f"QPushButton{{background:transparent; color:{pal['muted']}; border:none; border-radius:12px; padding:0; font-size:15px;}}"
            f"QPushButton:hover{{background:{pal['hover']}; color:{pal['ink']};}}"
        )

    def show_status(self, stage: str, message: str, *, summary: str = "") -> None:
        self._apply_card_theme()
        pal = current_palette()
        self._summary = summary
        is_result = bool(summary)
        titles = {
            "running": "委托进行中",
            "summary": "结果已生成",
            "done": "委托完成",
            "error": "委托出错",
        }
        self.title_label.setText(titles.get(stage, "任务状态"))
        self.body_label.setText(self._clip(summary, 180) if is_result else message)
        self.actions.setVisible(is_result)

        tones = {
            "running": (str(pal["brand_fill"]), str(pal["brand_ink"]), str(pal["brand_line"])),
            "summary": (str(pal["brand_fill"]), str(pal["brand_ink"]), str(pal["brand_line"])),
            "done": ("#163226" if pal["dark"] else "#eaf8f0", "#58d39c" if pal["dark"] else "#137247", "#23533d" if pal["dark"] else "#b7e4cb"),
            "error": ("#381c1e" if pal["dark"] else "#fef0ef", "#f28b82" if pal["dark"] else "#b4322a", "#5c2b2e" if pal["dark"] else "#f5c2be"),
        }
        bg, fg, border = tones.get(stage, (str(pal["bg_soft"]), str(pal["muted"]), str(pal["border"])))
        self.stage_label.setText({"running": "进行中", "summary": "报告", "done": "完成", "error": "错误"}.get(stage, "状态"))
        self.stage_label.setStyleSheet(
            f"background:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:10px; padding:2px 9px; font-size:11px; font-weight:600;"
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
    server_status_requested = Signal()
    meeting_requested = Signal()
    life_requested = Signal()  # 右键菜单「观察日常」:直接打开桌宠空间『日常』观察舱
    settings_requested = Signal()  # 右键菜单「⚙ 设置」:交由托盘控制器打开桌宠空间设置窗
    quit_requested = Signal()  # 右键菜单「退出」:走托盘统一安全退出链
    passthrough_changed = Signal(bool)  # 鼠标穿透开关状态变化
    tts_preview_state = Signal(str, str, str)
    _companion_cmd_received = Signal(dict)

    def __init__(self, mode: str = "default", *, harness) -> None:
        """harness: the app's shared Harness, handed to the chat panel."""
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._mode = "default"
        self._chat_h = CHAT_DEFAULT_H
        # 用户拖过手柄后为 True：自适应不再覆盖他的选择
        self._chat_h_locked = False
        # 上一次为输入条预留的高度（用于发现它的需求变了）
        self._footer_h = 0
        self._footer_sync_pending = False
        self._chat_visible = False
        self._drag_offset: QPoint | None = None
        self._drag_last_x: int | None = None
        self._drag_was_moved = False
        # 用户点「显示桌宠」后为 True：当前全屏免打扰期间暂不自动隐藏，避免「显示了又没了」
        self._force_visible = False
        self._passthrough = False
        self._meeting_running = False
        self._server_label = ""
        self._server_state = ""
        self._badge_toast_active = False
        self._sprite_top_ratio: float | None = None
        self._visibility_revision = 0
        self._voice = None  # VoicePlayer 懒加载;False = 初始化失败不再试
        self._voice_closed = False
        self._badge_toast_timer = QTimer(self)
        self._badge_toast_timer.setSingleShot(True)
        self._badge_toast_timer.timeout.connect(self._on_badge_toast_timeout)
        self._restore_animation_timer = QTimer(self)
        self._restore_animation_timer.setSingleShot(True)
        self._restore_animation_timer.timeout.connect(self._restore_default_animation)
        self._idle_animation_timer = QTimer(self)
        self._idle_animation_timer.setSingleShot(True)
        self._idle_animation_timer.timeout.connect(self._on_idle_animation_timeout)
        self._meeting_notice = _MeetingNotice()
        self._meeting_notice.open_requested.connect(self.meeting_requested.emit)
        self._build_ui(harness)
        self._apply_heights()
        self._place_bottom_right()
        self._schedule_idle_animation()
        self._companion_cmd_received.connect(self._apply_companion_command)
        self._unsub_companion_cmd = event_bus.subscribe(
            self._on_companion_bus_event,
            event_types={COMPANION_COMMAND_EVENT, "admin.settings_changed"},
        )
        self._publish_companion_state()

    def _build_ui(self, harness) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        # 整栏竖排的间距由各块自己给:消息区和立绘之间要贴紧(靠立绘顶部那段
        # 透明留白当视觉间隔就够),输入条上方才需要真的留一道缝。这里一律 0,
        # 免得每个间隙都白送 6px,把桌宠推得离对话很远。
        outer.setSpacing(0)

        # —— 立绘区（拖动整窗）——
        self._sprite_host = QWidget()
        self._sprite_host.setStyleSheet("background:transparent;")
        sprite_grid = QGridLayout(self._sprite_host)
        self._sprite_grid = sprite_grid
        sprite_grid.setContentsMargins(8, 0, 8, 0)
        sprite_grid.setVerticalSpacing(0)

        self.sprite = self._make_sprite(SPRITE_SIZE_COMPACT)
        touch_sig = getattr(self.sprite, "touch_reacted", None)
        if touch_sig is not None:
            try:
                touch_sig.connect(self._on_sprite_touch_reacted)
            except Exception:  # noqa: BLE001
                pass
        bounds_sig = getattr(self.sprite, "content_bounds_changed", None)
        if bounds_sig is not None:
            try:
                bounds_sig.connect(self._on_sprite_bounds_changed)
            except Exception:  # noqa: BLE001
                pass
        self._sprite_viewport = QWidget()
        self._sprite_viewport.setStyleSheet("background:transparent;")
        self._sprite_viewport.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground
        )
        self.sprite.setParent(self._sprite_viewport)
        self.sprite.move(0, 0)
        sprite_grid.addWidget(
            self._sprite_viewport,
            0,
            0,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
        )

        # 名牌与轻反馈气泡直接叠在立绘顶部透明留白内（贴近猫耳/头顶，不再在头顶外额外撑高 30px）
        self.badge = QLabel(f"● {assistant_display_name()}")
        self.badge.setTextFormat(Qt.TextFormat.PlainText)
        self.badge.setVisible(False)
        self.badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._refresh_badge_style()
        sprite_grid.addWidget(
            self.badge,
            0,
            0,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
        )
        self.badge.raise_()
        self._sprite_host.installEventFilter(self)
        self._sprite_viewport.installEventFilter(self)
        self.sprite.installEventFilter(self)

        # —— 聊天面板（常驻，构造后把它的两块分开摆）——
        self.chat = ChatPanel(self._mode, harness=harness)
        self.chat.animation_requested.connect(self._play_chat_animation)
        # 立绘支持情绪表情时才让 LLM 输出情绪标记(Live2DPet 有 set_emotion,占位外观 没有)
        self.chat.set_emotion_enabled(hasattr(self.sprite, "set_emotion"))
        self.chat.emotion_detected.connect(self._on_chat_emotion)
        self.chat.reply_finished.connect(self._on_reply_finished)
        self.chat.voice_recording_started.connect(self._on_voice_recording_started)
        # 聊天框里的「收起」按钮 / Esc:隐藏聊天、回全身立绘
        self.chat.collapse_requested.connect(lambda: self.set_chat_visible(False))
        # 聊天框里的「⚙」:和右键菜单走同一条路,交给托盘控制器开后台
        self.chat.settings_requested.connect(self.settings_requested.emit)
        # 内容变长/变短 → 消息区自适应高度（长回复尽量一屏装下）
        self.chat.preferred_height_changed.connect(self._on_preferred_height)
        # 把 PDF 拖到立绘/消息区任何位置都算「给桌宠资料」:由聊天面板预填导入话术
        self.setAcceptDrops(True)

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
        # 上边距 6 就是输入条和立绘之间那道缝(外层 spacing 已归零)
        panel_layout.setContentsMargins(2, _STACK_GAP, 2, 0)
        panel_layout.setSpacing(4)
        panel_layout.addWidget(self.chat.footer)

        # 底部拖拽手柄
        self.handle = _ResizeHandle(self._on_handle_drag)
        panel_layout.addWidget(self.handle)

        # 页脚与消息区共享左右边界。
        self._panel.setFixedWidth(CHAT_FOOTER_WIDTH)
        outer.addWidget(self._panel, 0, Qt.AlignmentFlag.AlignRight)

    def _make_sprite(self, size: int):
        """优先加载用户配置的 Live2D，缺失或加载失败时显示占位外观。

        Live2DPet 与 PetPlaceholder 接口一致（set_animation / setFixedDisplaySize / 拖动回调），
        窗口其余代码共用这套接口。任何异常或模型没真正加载上 → 回退 PetPlaceholder。
        """
        args = (size, self._drag_window, self.toggle_chat, self._show_pet_menu)
        live2d_enabled = is_companion_live2d_enabled()
        model_path = get_companion_live2d_path() if live2d_enabled else None
        try:
            fps_preset = str(load_app_config().get("companionFps") or "")
        except Exception:  # noqa: BLE001
            fps_preset = ""
        self._loaded_live2d_enabled = live2d_enabled
        self._loaded_model_path = str(model_path or "")
        self._loaded_fps_preset = fps_preset
        if live2d_enabled and model_path:
            try:
                from personai.desktop.live2d_pet import Live2DPet

                pet = Live2DPet(model_path, *args)
                if pet.loaded:
                    return pet
                pet.deleteLater()
            except Exception as e:  # noqa: BLE001
                _log.warning(f"立绘构建失败，使用占位外观：{e}")
        return PetPlaceholder(*args)

    @property
    def has_loaded_model(self) -> bool:
        return bool(getattr(self.sprite, "loaded", False))

    def _wire_sprite_signals(self, sprite: QWidget) -> None:
        touch_sig = getattr(sprite, "touch_reacted", None)
        if touch_sig is not None:
            try:
                touch_sig.connect(self._on_sprite_touch_reacted)
            except Exception:  # noqa: BLE001
                pass
        bounds_sig = getattr(sprite, "content_bounds_changed", None)
        if bounds_sig is not None:
            try:
                bounds_sig.connect(self._on_sprite_bounds_changed)
            except Exception:  # noqa: BLE001
                pass
        if self._voice:
            mouth = getattr(sprite, "set_mouth_level", None)
            if callable(mouth):
                try:
                    self._voice.mouth_level.connect(mouth)
                except Exception:  # noqa: BLE001
                    pass

    def _reload_sprite_if_needed(self) -> None:
        """在设置中心切换 Live2D 开关、模型或帧率预设后，免重启热替换桌面立绘。"""
        was_enabled = bool(getattr(self, "_loaded_live2d_enabled", True))
        new_enabled = is_companion_live2d_enabled()
        new_path = str(get_companion_live2d_path() or "") if new_enabled else ""
        try:
            new_fps = str(load_app_config().get("companionFps") or "")
        except Exception:  # noqa: BLE001
            new_fps = ""
        if (
            new_enabled == was_enabled
            and new_path == getattr(self, "_loaded_model_path", "")
            and new_fps == getattr(self, "_loaded_fps_preset", "")
        ):
            self._apply_heights()
            self._refresh_badge_style()
            self._publish_companion_state()
            return

        geo = self.geometry()
        right = geo.right()
        bottom = geo.bottom()

        had_model = self.has_loaded_model
        old = self.sprite
        old_timer = getattr(old, "_timer", None)
        if old_timer is not None:
            try:
                old_timer.stop()
            except Exception:  # noqa: BLE001
                pass
        old_handle = getattr(old, "_handle", None)
        old_renderer = getattr(old, "_renderer", None)
        old.removeEventFilter(self)
        old.hide()
        old.setParent(None)
        if old_handle is not None and old_renderer is not None:
            release = getattr(old_renderer, "release_handle", None)
            if callable(release):
                release(old_handle)
            old._handle = None
        old.deleteLater()

        self._sprite_top_ratio = None
        self.sprite = self._make_sprite(SPRITE_SIZE_COMPACT)
        self._wire_sprite_signals(self.sprite)
        self.sprite.setParent(self._sprite_viewport)
        self.sprite.move(0, 0)
        self.sprite.show()
        self.sprite.installEventFilter(self)
        self.badge.raise_()
        self.chat.set_emotion_enabled(hasattr(self.sprite, "set_emotion"))
        self._apply_heights()
        self.move(right - self.width() + 1, bottom - self.height() + 1)
        self._clamp_to_screen()
        self._refresh_badge_style()
        self._sync_sprite_working_state()
        self._publish_companion_state()
        if not new_enabled:
            # 关闭 Live2D 渲染时直接隐藏整个桌面悬浮桌宠窗，不留下占位紫框。
            if self._chat_visible:
                self.set_chat_visible(False)
            self.hide()
        elif self.has_loaded_model and (not was_enabled or (not had_model and self._visibility_revision == 0)):
            self.show()
            self.raise_()

    def _on_chat_emotion(self, emotion: str) -> None:
        set_emotion = getattr(self.sprite, "set_emotion", None)
        if callable(set_emotion):
            set_emotion(emotion)

    def _ensure_voice_player(self):
        """懒加载唯一播放器；聊天朗读和设置试听必须共用这条口型链路。"""
        if self._voice_closed:
            return None
        if self._voice is None:
            try:
                from personai.speech.voice import VoicePlayer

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

    def shutdown_voice(self) -> None:
        self._teardown_companion_bus()
        self._voice_closed = True
        if self._voice:
            self._voice.shutdown()

    def _teardown_companion_bus(self) -> None:
        unsub = getattr(self, "_unsub_companion_cmd", None)
        if callable(unsub):
            self._unsub_companion_cmd = None
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        clear_companion_capabilities()

    def _publish_companion_state(self) -> None:
        snap_fn = getattr(self.sprite, "capability_snapshot", None)
        base = snap_fn() if callable(snap_fn) else {"live2d": False}
        publish_companion_capabilities(
            {
                **base,
                "available": True,
                "scale": self.companion_scale(),
                "half_body_dock": self.half_body_dock(),
            }
        )

    def _on_companion_bus_event(self, event: dict) -> None:
        ev_type = event.get("type")
        payload = event.get("payload")
        if ev_type == "admin.settings_changed":
            if isinstance(payload, dict) and payload.get("section") == "appearance":
                self._companion_cmd_received.emit({"__reload_appearance": True})
            return
        if isinstance(payload, dict):
            self._companion_cmd_received.emit(dict(payload))

    def _apply_companion_command(self, cmd: dict) -> None:
        """在 Qt 主线程执行大模型下发的 Live2D 身体/表情/换装/尺寸指令。"""
        if cmd.get("__reload_appearance"):
            self._reload_sprite_if_needed()
            return
        if cmd.get("reset_toggles"):
            reset_fn = getattr(self.sprite, "reset_toggles", None)
            if callable(reset_fn):
                reset_fn()

        set_toggle = getattr(self.sprite, "set_toggle_expression", None)
        if callable(set_toggle):
            for name in cmd.get("disable_toggles") or []:
                set_toggle(str(name), False)
            for name in cmd.get("enable_toggles") or []:
                set_toggle(str(name), True)

        if "emotion" in cmd:
            emo = str(cmd.get("emotion") or "").strip()
            set_emo = getattr(self.sprite, "set_emotion", None)
            if callable(set_emo) and emo:
                set_emo(emo)

        if "expression" in cmd:
            set_raw = getattr(self.sprite, "set_raw_expression", None)
            if callable(set_raw):
                set_raw(cmd.get("expression"))

        action = str(cmd.get("action") or "").strip().lower()
        if action:
            play_gesture = getattr(self.sprite, "play_gesture", None)
            if action in {"nod", "shake", "tilt", "bounce"} and callable(play_gesture):
                play_gesture(action)
            elif action == "idle":
                self._restore_default_animation()
            else:
                self._play_temporary_animation(action, 1800)

        if "scale" in cmd and cmd["scale"] is not None:
            self.set_companion_scale(float(cmd["scale"]))

        if "half_body_dock" in cmd and cmd["half_body_dock"] is not None:
            self.set_half_body_dock(bool(cmd["half_body_dock"]))

        bubble = str(cmd.get("bubble") or "").strip()
        if bubble:
            self._show_badge_toast(bubble, 2200)

        self._publish_companion_state()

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
        if watched in {self._sprite_host, self._sprite_viewport, self.sprite}:
            if event.type() == QEvent.Type.Wheel and (
                event.modifiers() & Qt.KeyboardModifier.ControlModifier
            ):
                delta_y = event.angleDelta().y()
                if delta_y != 0:
                    step = SCALE_WHEEL_STEP if delta_y > 0 else -SCALE_WHEEL_STEP
                    self.set_companion_scale(self.companion_scale() + step)
                event.accept()
                return True
            if event.type() == QEvent.Type.Enter:
                if not self._chat_visible:
                    if not getattr(self, "_badge_toast_active", False) and not self.badge.isVisible():
                        self._refresh_badge_style()
                    self.badge.setVisible(True)
                    self.badge.raise_()
                self._on_pet_hover_enter()
            elif event.type() == QEvent.Type.Leave:
                QTimer.singleShot(80, self._hide_badge_if_not_hovered)
        return super().eventFilter(watched, event)

    def _hide_badge_if_not_hovered(self) -> None:
        if not self._sprite_host.underMouse() and not self.sprite.underMouse():
            if not getattr(self, "_badge_toast_active", False):
                self.badge.setVisible(False)
            self._on_pet_hover_leave()

    def _show_badge_toast(self, text: str, duration_ms: int = 1600) -> None:
        if self._chat_visible or not hasattr(self, "badge"):
            return
        self._badge_toast_active = True
        self._refresh_badge_style(toast_text=text)
        self.badge.setVisible(True)
        self.badge.raise_()
        timer = getattr(self, "_badge_toast_timer", None)
        if timer is not None:
            timer.start(max(600, int(duration_ms)))

    def _on_badge_toast_timeout(self) -> None:
        self._badge_toast_active = False
        if self._chat_visible:
            self.badge.setVisible(False)
            return
        if self._sprite_host.underMouse() or self.sprite.underMouse():
            self._refresh_badge_style()
            self.badge.setVisible(True)
        else:
            self.badge.setVisible(False)

    def _on_sprite_touch_reacted(self, line: str) -> None:
        if line:
            self._show_badge_toast(line, 1600)

    def _on_pet_hover_enter(self) -> None:
        if self._drag_offset is None and not self._chat_visible:
            self._play_temporary_animation("waving", 900)

    def _on_pet_hover_leave(self) -> None:
        if self._drag_offset is None and not self._chat_visible:
            self._play_temporary_animation("shy", 800)

    def _apply_heights(self) -> None:
        self._update_sprite_size()
        if self._chat_visible:
            self._badge_toast_active = False
            self.badge.setVisible(False)
        # 立绘区高度直接等于立绘可视高度（名牌叠在立绘顶部留白内，不再额外撑高）
        host_h = self._sprite_viewport.height()
        self._sprite_host.setFixedHeight(host_h)
        self._msg_area.setVisible(self._chat_visible)
        self._panel.setVisible(self._chat_visible)

        if not self._chat_visible:
            width = max(WIN_WIDTH_COMPACT, self._sprite_viewport.width() + 16)
            self.setFixedSize(width, host_h)
            return

        # 单栏竖排:整栏同宽,消息区高度由拖拽手柄控制
        self._msg_area.setFixedHeight(self._chat_h)
        self._msg_area.setFixedWidth(CHAT_COLUMN_WIDTH - 4)
        width = max(CHAT_COLUMN_WIDTH, self._sprite_viewport.width() + 16)
        # 输入条 hasHeightForWidth=True（内部输入框随列宽换行），外层布局是按
        # heightForWidth(width) 给它分高度的，而 sizeHint() 是按理想宽度算的：
        # 只要出现气泡，两者就差 13px。窗口若按 sizeHint() 算就会矮 13px，
        # QVBoxLayout 只能把输入条往上顶，结果立绘压住输入条。
        # 所以必须用真实列宽去问它要多高，两种算法取大。
        footer_h = self._footer_height(width)
        self._footer_h = footer_h
        # 外层 spacing 是 0，唯一的间隙是输入条自己的上边距（已含在 footer_h 里）。
        # 再额外加 _STACK_GAP 会算两遍，窗口底部会留出一条空白。
        self.setFixedSize(
            width,
            self._chat_h + host_h + footer_h,
        )

    def _footer_height(self, width: int) -> int:
        """输入条在给定列宽下实际需要多高。

        sizeHint() 只按理想宽度算，窄列宽下会低估（内部 HBox 行会因内容变化
        从 28px 长到 41px）。低估会让外层布局把输入条往上顶，压住立绘。
        """
        height = max(self._panel.sizeHint().height(), _FOOTER_MIN_H)
        if self._panel.hasHeightForWidth():
            height = max(height, self._panel.heightForWidth(width))
        return height

    def _sync_footer_height(self) -> None:
        """输入条需求变了就重算窗口高度。

        加气泡、出提示行都会改变输入条内部 HBox 的高度，但不会调 _apply_heights；
        不补这一手，窗口就停在旧高度，布局只能把输入条往上挤。
        """
        self._footer_sync_pending = False
        if not self._chat_visible:
            return
        width = max(CHAT_COLUMN_WIDTH, self._sprite_viewport.width() + 16)
        if self._footer_height(width) == self._footer_h:
            return
        self._apply_heights()
        if self.layout() is not None:
            self.layout().activate()

    def _on_handle_drag(self, delta: int) -> None:
        # 锚定底边：向下拖手柄 → 对话框变高；窗口顶部上移保持底边不动
        geo = self.geometry()
        bottom = geo.bottom()
        new_h = max(CHAT_MIN_H, min(CHAT_MAX_H, self._chat_h + delta))
        if new_h == self._chat_h:
            return
        # 用户亲自拖过手柄就不再自动改高度：他的手选优先于自适应
        self._chat_h_locked = True
        self._chat_h = new_h
        self._apply_heights()
        self.move(self.x(), bottom - self.height() + 1)
        self._clamp_to_screen()

    def _auto_height_cap(self) -> int:
        """自适应高度上限：不超过固定上限，也不占满屏高（留出桌面空间）。"""
        screen = self._screen_for_geometry()
        limit = CHAT_MAX_H
        if screen is not None:
            limit = min(limit, int(screen.availableGeometry().height() * _AUTO_HEIGHT_SCREEN_RATIO))
        return max(CHAT_MIN_H, limit)

    def _on_preferred_height(self, needed: int) -> None:
        """聊天内容变高/变矮时自动调整消息区高度，始终锚定窗口底边。"""
        if self._chat_h_locked or not self._chat_visible:
            return
        target = max(CHAT_MIN_H, min(self._auto_height_cap(), int(needed)))
        if target == self._chat_h:
            return
        geo = self.geometry()
        bottom = geo.bottom()
        self._chat_h = target
        self._apply_heights()
        self.move(self.x(), bottom - self.height() + 1)
        self._clamp_to_screen()
        self._msg_area.setVisible(self._chat_visible)

    def _place_bottom_right(self) -> None:
        screens = QGuiApplication.screens()
        screen = QGuiApplication.primaryScreen() if screens else None
        geo = screen.availableGeometry() if screen is not None else self.geometry()
        y = (
            geo.bottom() - self.height() + 1
            if self.half_body_dock() and not self._chat_visible
            else max(geo.top(), geo.bottom() - self.height() - 24)
        )
        self.move(
            geo.right() - self.width() - 36,
            y,
        )
        self._anchor_meeting_notice()

    def _clamp_to_screen(self) -> None:
        # 顶部/左右不许拖丢；开启「半身贴底」时收起态自动吸附在任务栏上沿，
        # 未开启时底部放开——允许把立绘下半身拖出屏幕(腿沉到任务栏后面)，至少留 _MIN_VISIBLE_PX 可见。
        screen = self._screen_for_geometry()
        if screen is None:
            return
        avail = screen.availableGeometry()
        full = screen.geometry()
        x = min(max(self.x(), avail.left()), avail.right() - self.width())
        if self.half_body_dock() and not self._chat_visible:
            y = avail.bottom() - self.height() + 1
        else:
            y = min(max(self.y(), avail.top()), full.bottom() - _MIN_VISIBLE_PX)
        self.move(x, y)
        self._anchor_meeting_notice()

    def _screen_for_geometry(self):
        """选择窗口当前所在的屏幕，而不是固定使用主屏。"""
        screens = QGuiApplication.screens()
        if not screens:
            return None
        rect = self.geometry()
        best = max(
            screens,
            key=lambda s: rect.intersected(s.availableGeometry()).width()
            * rect.intersected(s.availableGeometry()).height(),
        )
        inter = rect.intersected(best.availableGeometry())
        if not inter.isEmpty():
            return best
        cursor = QGuiApplication.screenAt(QCursor.pos())
        return cursor or QGuiApplication.primaryScreen() or screens[0]

    def is_mostly_offscreen(self) -> bool:
        """窗口与可用桌面的交集面积是否过小（拖丢/多屏切换后常见）。"""
        screens = QGuiApplication.screens()
        if not screens:
            return False
        rect = self.geometry()
        inter = max(
            (rect.intersected(s.availableGeometry()) for s in screens),
            key=lambda r: r.width() * r.height(),
        )
        if inter.isEmpty():
            return True
        area = inter.width() * inter.height()
        mine = max(1, self.width() * self.height())
        return area < max(_MIN_VISIBLE_PX * _MIN_VISIBLE_PX, mine // 4)

    def ensure_visible(self) -> None:
        """托盘「显示桌宠」/双击托盘：强制可见并回到可点区域。

        解决：连续拖动后整窗出屏、只 show() 仍看不见；以及用户主动显示时
        覆盖当前全屏免打扰的自动隐藏。
        """
        self._force_visible = True
        self._visibility_revision += 1
        # show() 不会还原最小化窗口；先恢复正常状态，避免托盘显示成功但用户仍看不见。
        if self.isMinimized():
            self.showNormal()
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
        """用户主动隐藏：免打扰结束后也保持隐藏。"""
        self._visibility_revision += 1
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

    def _companion_display_prefs(self) -> tuple[float, bool]:
        """返回 (companionScale, companionHalfBodyDock)。异常或未配置时回退 (1.0, False)。"""
        try:
            cfg = load_app_config()
        except Exception:  # noqa: BLE001
            return 1.0, False
        try:
            raw_scale = cfg.get("companionScale")
            scale = 1.0 if raw_scale is None else float(raw_scale)
        except (TypeError, ValueError):
            scale = 1.0
        scale = min(max(scale, MIN_COMPANION_SCALE), MAX_COMPANION_SCALE)
        half_dock = bool(cfg.get("companionHalfBodyDock", False))
        return scale, half_dock

    def companion_scale(self) -> float:
        scale, _ = self._companion_display_prefs()
        return scale

    def half_body_dock(self) -> bool:
        _, half_dock = self._companion_display_prefs()
        return half_dock

    @serialized_app_config
    def _save_display_pref(self, key: str, value: object) -> None:
        try:
            cfg = load_app_config()
            cfg[key] = value
            save_app_config(cfg)
        except Exception:  # noqa: BLE001
            pass

    def set_companion_scale(self, scale: float) -> None:
        clamped = round(min(max(float(scale), MIN_COMPANION_SCALE), MAX_COMPANION_SCALE), 2)
        if abs(clamped - self.companion_scale()) < 1e-4:
            return
        geo = self.geometry()
        right = geo.right()
        bottom = geo.bottom()
        self._save_display_pref("companionScale", clamped)
        self._apply_heights()
        self.move(right - self.width() + 1, bottom - self.height() + 1)
        self._clamp_to_screen()
        self._show_badge_toast(f"立绘大小 · {round(clamped * 100)}%", 1200)

    def set_half_body_dock(self, enabled: bool) -> None:
        target = bool(enabled)
        if target == self.half_body_dock():
            return
        geo = self.geometry()
        right = geo.right()
        bottom = geo.bottom()
        self._save_display_pref("companionHalfBodyDock", target)
        self._apply_heights()
        screen = self._screen_for_geometry()
        if screen is not None and not self._chat_visible:
            avail = screen.availableGeometry()
            if target:
                bottom = avail.bottom()
            else:
                bottom = min(bottom, avail.bottom() - 8)
        self.move(right - self.width() + 1, bottom - self.height() + 1)
        self._clamp_to_screen()
        self._show_badge_toast("已吸附任务栏" if target else "已恢复全身立绘", 1400)

    def _update_sprite_size(self) -> None:
        # 聊天时切半身像、收起时回全身（若开启「半身贴底」则收起态保持半身）。占位控件探测后再调。
        scale, half_dock = self._companion_display_prefs()
        compact_size = max(48, round(SPRITE_SIZE_COMPACT * scale))
        expanded_size = max(48, round(SPRITE_SIZE_EXPANDED * scale))
        target_size = compact_size if not self._chat_visible else expanded_size
        set_crop = getattr(self.sprite, "set_bottom_crop", None)
        if callable(set_crop):
            rest_crop, chat_crop = self._sprite_crops()
            effective_rest = max(rest_crop, HALF_BODY_DOCK_CROP) if half_dock else rest_crop
            target_crop = chat_crop if self._chat_visible else effective_rest
            set_clipped = getattr(self.sprite, "set_clipped_display_state", None)
            if callable(set_clipped):
                try:
                    view_w, view_h = set_clipped(
                        max(compact_size, expanded_size),
                        target_crop,
                    )
                    self._set_sprite_viewport_size(view_w, view_h)
                    return
                except Exception as e:  # noqa: BLE001
                    _log.warning(f"切换立绘裁剪视口失败：{e}")
            set_state = getattr(self.sprite, "set_display_state", None)
            if callable(set_state):
                try:
                    set_state(target_size, target_crop)
                    self._sync_sprite_viewport()
                    return
                except Exception as e:  # noqa: BLE001 — 裁剪失败不该影响聊天开合
                    _log.warning(f"切换立绘显示状态失败：{e}")
            try:
                set_crop(target_crop)
            except Exception as e:  # noqa: BLE001 — 裁剪失败不该影响聊天开合
                _log.warning(f"切换立绘裁剪失败：{e}")
        if not self._chat_visible:
            self.sprite.setFixedDisplaySize(compact_size)
            self._sync_sprite_viewport()
            return
        self.sprite.setFixedDisplaySize(expanded_size)
        self._sync_sprite_viewport()

    def _set_sprite_viewport_size(self, width: int, height: int) -> None:
        viewport = getattr(self, "_sprite_viewport", None)
        if viewport is None:
            return
        viewport.setFixedSize(max(1, int(width)), max(1, int(height)))
        self.sprite.move(0, 0)

    def _sync_sprite_viewport(self) -> None:
        self._set_sprite_viewport_size(self.sprite.width(), self.sprite.height())

    def set_server_status(self, state: str, label: str) -> None:
        if (self._server_state, self._server_label) == (state, label):
            return
        previous = self._server_state
        self._server_state, self._server_label = state, label
        if state != previous:
            self._restore_default_animation()
        if label:
            self._refresh_badge_style()
            self._show_badge_toast(label, 2500)
        else:
            self._badge_toast_timer.stop()
            self._refresh_badge_style()
            self._on_badge_toast_timeout()

    def show_server_notice(self, text: str) -> None:
        self._show_badge_toast(text[:55], 4000)

    def _default_animation(self) -> str:
        return "serious" if self._server_state in {"working", "waiting"} else "idle"

    def _working(self) -> bool:
        if self._server_label:
            return self._server_state in {"working", "waiting"}
        return bool(getattr(getattr(self, "chat", None), "_busy", False)) or self._meeting_running

    def _sync_sprite_working_state(self) -> None:
        setter = getattr(self.sprite, "set_working_state", None)
        if not callable(setter):
            return
        setter(self._working())

    def _restore_default_animation(self) -> None:
        self._sync_sprite_working_state()
        if self._drag_offset is None:
            self.sprite.set_animation(self._default_animation())

    def _play_temporary_animation(self, animation: str, duration_ms: int = 1400) -> None:
        self._restore_animation_timer.stop()
        self.sprite.set_animation(animation)
        self._restore_animation_timer.start(duration_ms)

    def _schedule_idle_animation(self) -> None:
        self._idle_animation_timer.start(random.randint(9000, 16000))

    def _on_idle_animation_timeout(self) -> None:
        self._sync_sprite_working_state()
        busy = self._working() or self._server_state == "sleeping"
        if self.isVisible() and self._drag_offset is None and not busy:
            play_prop = getattr(self.sprite, "play_idle_prop", None)
            if (
                not self._chat_visible
                and callable(play_prop)
                and random.random() < 0.35
                and play_prop(random.randint(3600, 5200))
            ):
                pass
            else:
                animation = random.choice(("waving", "cheerful"))
                self._play_temporary_animation(animation, random.randint(900, 1500))
        self._schedule_idle_animation()

    def _play_chat_animation(self, animation: str) -> None:
        self._restore_animation_timer.stop()
        self.sprite.set_animation(animation)
        self._sync_sprite_working_state()
        QTimer.singleShot(0, self._sync_sprite_working_state)
        if animation in {"cheerful", "serious"}:
            self._restore_animation_timer.start(1400)

    def show_meeting_status(self, stage: str, message: str) -> None:
        self._meeting_running = stage == "running"
        self._sync_sprite_working_state()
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
        self._meeting_running = False
        self._sync_sprite_working_state()
        self._meeting_notice.show_status("done", "委托完成", summary=summary)
        self._meeting_notice.anchor_to(self)
        self._meeting_notice.show()
        self._meeting_notice.raise_()
        self._play_temporary_animation("cheerful", 1800)

    def _anchor_meeting_notice(self) -> None:
        if hasattr(self, "_meeting_notice") and self._meeting_notice.isVisible():
            self._meeting_notice.anchor_to(self)

    def _on_sprite_bounds_changed(self, top_ratio: float, _bottom_ratio: float) -> None:
        self._sprite_top_ratio = float(top_ratio)
        if hasattr(self, "badge") and self.badge.isVisible():
            self._refresh_badge_style()

    def _refresh_badge_style(self, *, toast_text: str | None = None) -> None:
        pal = current_palette()
        bg = "rgba(23, 25, 31, 224)" if pal["dark"] else "rgba(255, 255, 255, 236)"
        label = toast_text or self._server_label or f"● {assistant_display_name()}"
        top_margin = 4
        top_ratio = getattr(self, "_sprite_top_ratio", None)
        viewport = getattr(self, "_sprite_viewport", None)
        if top_ratio is not None and viewport is not None and viewport.height() > 0:
            head_y = round(top_ratio * viewport.height())
            top_margin = max(2, min(head_y - 6, viewport.height() // 4))
        style_sheet = (
            f"background:{bg}; color:{pal['ink']};"
            f"border:1px solid {pal['border']}; border-radius:10px;"
            f"margin-top:{top_margin}px; padding:2px 9px; font-size:11px; font-weight:600;"
        )
        render_key = (label, style_sheet)
        if getattr(self, "_last_badge_render", None) == render_key:
            return
        self._last_badge_render = render_key
        self.badge.setText(label)
        self.badge.setStyleSheet(style_sheet)

    @property
    def click_passthrough(self) -> bool:
        return bool(getattr(self, "_passthrough", False))

    def set_click_passthrough(self, enabled: bool) -> None:
        """开启/关闭鼠标穿透（半透明 45%，鼠标直接点穿到下层窗口）。"""
        target = bool(enabled)
        if getattr(self, "_passthrough", False) == target:
            return
        self._passthrough = target
        was_visible = self.isVisible()
        if target and self._chat_visible:
            self.set_chat_visible(False)
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, target)
        self.setWindowOpacity(0.45 if target else 1.0)
        if was_visible:
            self.show()
            if not target:
                self.raise_()
        self.passthrough_changed.emit(target)

    @serialized_app_config
    def _toggle_pet_voice(self, checked: bool) -> None:
        cfg = load_app_config()
        cfg["voiceEnabled"] = bool(checked)
        try:
            save_app_config(cfg)
        except Exception:  # noqa: BLE001
            pass

    def _request_pet_quit(self) -> None:
        handler = getattr(self, "_quit_handler", None)
        if callable(handler):
            handler()
            return
        self.quit_requested.emit()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _show_pet_menu(self, global_pos) -> None:
        menu = create_styled_menu(self, compact=True)

        server = menu.addAction("服务器桌宠…")
        server.triggered.connect(lambda _checked=False: self.server_status_requested.emit())
        act_chat = menu.addAction("收起对话" if self._chat_visible else "展开对话")
        act_chat.triggered.connect(self.toggle_chat)
        act_meeting = menu.addAction("打开工作台")
        act_meeting.triggered.connect(self.meeting_requested.emit)
        menu.addSeparator()

        anim_menu = create_styled_menu(menu, compact=True)
        anim_menu.setTitle("互动动作")
        play_gesture = getattr(self.sprite, "play_gesture", None)
        for label, anim_key in (
            ("挥手", "waving"),
            ("雀跃", "cheerful"),
            ("认真", "serious"),
            ("害羞", "shy"),
        ):
            item = anim_menu.addAction(label)
            item.triggered.connect(lambda _checked=False, k=anim_key: self._play_temporary_animation(k, 1600))
        if callable(play_gesture):
            anim_menu.addSeparator()
            for label, g_key in (("点头", "nod"), ("摇头", "shake"), ("歪头", "tilt")):
                item = anim_menu.addAction(label)
                item.triggered.connect(lambda _checked=False, k=g_key: play_gesture(k))
        menu.addMenu(anim_menu)

        get_toggles = getattr(self.sprite, "available_toggles", None)
        toggles = get_toggles() if callable(get_toggles) else []
        if toggles:
            outfit_menu = create_styled_menu(menu, compact=True)
            outfit_menu.setTitle("装扮配件")
            get_active = getattr(self.sprite, "active_toggles", None)
            active_set = get_active() if callable(get_active) else set()
            set_toggle = getattr(self.sprite, "set_toggle_expression", None)

            def _on_toggle(expr: str, checked: bool) -> None:
                if callable(set_toggle):
                    set_toggle(expr, checked)
                    self._publish_companion_state()

            for expr_name in toggles:
                act_expr = outfit_menu.addAction(expr_name)
                act_expr.setCheckable(True)
                act_expr.setChecked(expr_name in active_set)
                act_expr.toggled.connect(
                    lambda checked, n=expr_name: _on_toggle(n, checked)
                )
            reset_fn = getattr(self.sprite, "reset_toggles", None)
            if callable(reset_fn):
                outfit_menu.addSeparator()
                act_reset_outfit = outfit_menu.addAction("恢复默认")
                act_reset_outfit.setEnabled(bool(active_set))
                act_reset_outfit.triggered.connect(
                    lambda: (reset_fn(), self._publish_companion_state())
                )
            menu.addMenu(outfit_menu)

        prefs_menu = create_styled_menu(menu, compact=True)
        prefs_menu.setTitle("显示与偏好")
        act_voice = prefs_menu.addAction("语音朗读")
        act_voice.setCheckable(True)
        try:
            act_voice.setChecked(bool(load_app_config().get("voiceEnabled", True)))
        except Exception:  # noqa: BLE001
            act_voice.setChecked(True)
        act_voice.toggled.connect(self._toggle_pet_voice)

        act_dock = prefs_menu.addAction("半身贴底")
        act_dock.setCheckable(True)
        act_dock.setChecked(self.half_body_dock())
        act_dock.toggled.connect(self.set_half_body_dock)

        act_passthrough = prefs_menu.addAction("鼠标穿透")
        act_passthrough.setCheckable(True)
        act_passthrough.setChecked(self.click_passthrough)
        act_passthrough.toggled.connect(self.set_click_passthrough)

        prefs_menu.addSeparator()
        cur_scale = self.companion_scale()
        for label, preset_scale in (
            ("缩放 75%", 0.75),
            ("缩放 100%", 1.00),
            ("缩放 125%", 1.25),
            ("缩放 150%", 1.50),
        ):
            act_scale = prefs_menu.addAction(label)
            act_scale.setCheckable(True)
            act_scale.setChecked(abs(cur_scale - preset_scale) < 0.04)
            act_scale.triggered.connect(
                lambda _checked=False, s=preset_scale: self.set_companion_scale(s)
            )
        prefs_menu.addSeparator()
        act_reset = prefs_menu.addAction("回到右下角")
        act_reset.triggered.connect(self._place_bottom_right)
        menu.addMenu(prefs_menu)

        menu.addSeparator()
        act_hide = menu.addAction("关闭桌宠")
        act_hide.triggered.connect(self.request_hide)
        act_settings = menu.addAction("设置…")
        act_settings.triggered.connect(self.settings_requested.emit)
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(self._request_pet_quit)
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

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        from personai.desktop.chat_panel import dropped_study_paths

        if event.mimeData().hasUrls() and dropped_study_paths(event.mimeData().urls()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        from personai.desktop.chat_panel import dropped_study_paths

        paths = dropped_study_paths(event.mimeData().urls()) if event.mimeData().hasUrls() else []
        if not paths:
            super().dropEvent(event)
            return
        event.acceptProposedAction()
        # 资料拖到收起的桌宠上:先把聊天展开,用户才看得见预填的那句话
        if not self._chat_visible:
            self.set_chat_visible(True)
        self.chat.handle_dropped_files(paths)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh_visible_layout()
        QTimer.singleShot(0, self._refresh_visible_layout)

    def event(self, event):
        if event.type() in ABORT_EVENTS and getattr(self, '_drag_offset', None) is not None:
            sprite = getattr(self, 'sprite', None)
            if sprite is not None:
                end_drag(sprite)
            self._drag_offset = None
            self._drag_last_x = None
            self._drag_was_moved = False
        if event.type() == QEvent.Type.LayoutRequest and self._chat_visible:
            # 子控件（尤其输入条内部那行 HBox）需求高度变了，窗口高度要跟上。
            # 用 0ms 单发排队：在布局还没走完时改 setFixedSize 会递归。
            if not self._footer_sync_pending:
                self._footer_sync_pending = True
                QTimer.singleShot(0, self._sync_footer_height)
        return super().event(event)

    def hideEvent(self, event) -> None:
        if hasattr(self, "_meeting_notice"):
            self._meeting_notice.hide()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._teardown_companion_bus()
        super().closeEvent(event)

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
            was_dragging = self._drag_offset is not None
            self._drag_offset = None
            self._drag_last_x = None
            self._drag_was_moved = False
            if not was_dragging or not self.isVisible():
                return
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
            return

        if self._drag_offset is not None:
            if not self.isVisible() or not left_button_down():
                end_drag(self.sprite)
                self._drag_offset = None
                self._drag_last_x = None
                self._drag_was_moved = False
                return
            if self._drag_last_x is not None:
                dx = global_pos.x() - self._drag_last_x
                if abs(dx) > 1 or global_pos.y() != self.y():
                    self._drag_was_moved = True
            self._drag_last_x = global_pos.x()
            self.move(global_pos - self._drag_offset)
            self._anchor_meeting_notice()

"""可嵌入的聊天面板（PySide6）——桌宠窗口展开后内嵌于其中。

从独立 ChatWindow 抽出的纯组件：深色气泡、流式逐字、后台线程补全。
不含窗口外壳，由 PetWindow 在展开时塞进布局。

设计语言照搬自 SimplePetViewer.css：用户=紫蓝渐变右对齐，
助手=半透明白左对齐，流式末尾闪烁光标。
"""
from __future__ import annotations

import re
import threading
from datetime import datetime

from PySide6.QtCore import QBuffer, QEasingCurve, QEvent, QIODevice, QPoint, QPropertyAnimation, Qt, Signal, QObject, QTimer
from PySide6.QtGui import QImage, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QGraphicsOpacityEffect,
    QLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QListWidget,
    QListWidgetItem,
    QDialog,
    QMenu,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from personai.desktop.chat_rendering import clean_markdown_for_display, compact_label, markdown_to_html
from personai.desktop import emotion as emotion_mod
from personai.desktop.menu_style import apply_menu_theme, create_styled_menu, current_palette
from personai.desktop.voice_flow import VoiceFlow, VoiceUi
from personai.channels.conversation_bridge import ConversationBridge
from personai.config import load_app_config

from personai.common.log import get_logger

_log = get_logger("chat_panel")

USER_GRAD = "qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #667eea, stop:1 #764ba2)"
ASSISTANT_BG = "#34343f"
INPUT_BG = "#14141c"

# 拖进聊天区的文件:只认学习资料能吃的类型。目录也收(整个文件夹的教材)。
_DROP_SUFFIXES = frozenset({".pdf", ".md", ".markdown"})
_IMPORT_SUBJECT_PLACEHOLDER = "？"


def _local_time_label(value: str) -> str:
    """会话库存的是 UTC（结尾 Z），列表要显示本机时间。解析不了就原样截断。"""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value[:16].replace("T", " ")
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M")


def dropped_study_paths(urls: list) -> list[str]:
    """从拖拽 mimeData 的 urls 里挑出本地 PDF/MD 文件或目录，其它一律忽略。"""
    from pathlib import Path

    picked: list[str] = []
    for url in urls:
        try:
            if not url.isLocalFile():
                continue
            local = url.toLocalFile()
        except AttributeError:
            local = str(url)
        if not local:
            continue
        p = Path(local)
        if p.is_dir() or p.suffix.lower() in _DROP_SUFFIXES:
            picked.append(str(p))
    return picked


def build_import_prompt(paths: list[str]) -> tuple[str, int, int]:
    """拖入资料后预填进输入框的话。返回 (文本, 占位符起点, 占位符长度)。

    不直接导入:科目得用户说,而且导入本身要经过工具确认。预填一句话、
    把「？」选中,用户敲科目名回车就行——桌宠会调 import_study_material。
    """
    head = f"把这些资料导入学习库，科目是 {_IMPORT_SUBJECT_PLACEHOLDER}"
    body = "\n".join(paths)
    text = f"{head}\n{body}" if body else head
    start = head.index(_IMPORT_SUBJECT_PLACEHOLDER)
    return text, start, len(_IMPORT_SUBJECT_PLACEHOLDER)

# 每条气泡独立停留一段时间，过期后淡出；历史数据和滚动位置仍保留。
CHAT_BUBBLE_TIMEOUT_MS = 10_000
CHAT_BUBBLE_FADE_MS = 900
# 自适应高度时参考最近几条气泡（旧气泡淡出后就不再占可视预算）
_AUTO_GROW_BUBBLES = 2

# 气泡显示前剥 markdown 记号用的正则。刻意**保留换行**:分条和段落是模型的
# 表达结构,压成一行就全毁了(朗读才需要压行,见 voice.tts_text)。
# 图片必须排在链接前面,否则 ![alt](url) 会先被链接规则吃掉一个 "!"。


class _Signals(QObject):
    delta = Signal(str)
    reset = Signal()
    # Decision 0018: the default model failed and a fallback one answers.
    fallback = Signal(object)
    done = Signal(str, bool)
    failed = Signal(str)
    # 工具确认请求：worker 线程 → UI 线程。(interaction, box, evt)
    # UI 侧把结果写进 box 再 evt.set()，worker 阻塞等待。
    confirm = Signal(object, object, object)


class _Composer(QPlainTextEdit):
    """多行输入框：Enter 发送，Shift+Enter 保留换行。

    高度按内容自增:胶囊条要的是「一行高」的起点。QPlainTextEdit 默认会把
    布局给的空间吃满(实测撑到 92px,看着就是个方块而不是一根��),所以这里
    显式按行数定高,输入多行时才长高,到上限转为内部滚动。
    """

    send_requested = Signal()
    escape_pressed = Signal()  # 输入框里按 Esc:交给面板去收起聊天
    files_dropped = Signal(list)  # 拖进来的 PDF/MD 路径,交给面板预填导入话术
    image_pasted = Signal(object)  # 粘贴进来的图片(QImage),交给面板落盘并挂到待发消息

    _MIN_H = 30
    _MAX_H = 84

    def __init__(self) -> None:
        super().__init__()
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setPlaceholderText("和你的 AI 搭档说点什么…")
        self.setToolTip("Enter 发送，Shift+Enter 换行，Esc 收起；拖入 PDF 可导入学习资料")
        self.setFixedHeight(self._MIN_H)
        self.textChanged.connect(self._auto_grow)

    # QPlainTextEdit 默认会把拖进来的文件当文本插入一串 file:// 链接,
    # 这里截下来交给面板走导入流程;不是资料文件的就按默认行为
    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls() and dropped_study_paths(event.mimeData().urls()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls() and dropped_study_paths(event.mimeData().urls()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = dropped_study_paths(event.mimeData().urls()) if event.mimeData().hasUrls() else []
        if paths:
            event.acceptProposedAction()
            self.files_dropped.emit(paths)
            return
        super().dropEvent(event)

    # 剪贴板里的图片不能当文本插入:默认行为会插入一串空字符,用户以为没粘上。
    # 这里截下来交给面板落盘,输入框只显示一个占位提示。
    @staticmethod
    def _clipboard_image(mime) -> object:
        if mime is None or not mime.hasImage():
            return None
        image = mime.imageData()
        if isinstance(image, QImage) and not image.isNull():
            return image
        if isinstance(image, QPixmap) and not image.isNull():
            return image.toImage()
        return None

    def canInsertFromMimeData(self, source) -> bool:  # noqa: N802
        if self._clipboard_image(source) is not None:
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source) -> None:  # noqa: N802
        image = self._clipboard_image(source)
        if image is not None:
            self.image_pasted.emit(image)
            return
        super().insertFromMimeData(source)

    def _auto_grow(self) -> None:
        # QPlainTextDocumentLayout 的 documentSize().height() 是**行数**,不是像素
        lines = max(1, int(self.document().size().height()))
        wanted = lines * self.fontMetrics().lineSpacing() + 10
        self.setFixedHeight(max(self._MIN_H, min(wanted, self._MAX_H)))

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            self.send_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


_ZWSP = "\u200b"


# CJK text already breaks between characters; only other runs need help.
_CJK_RANGES = "".join(f"{chr(first)}-{chr(last)}" for first, last in (
    (0x2E80, 0x9FFF), (0xAC00, 0xD7AF), (0xF900, 0xFAFF), (0xFF00, 0xFFEF)))
# More than 16 characters with no whitespace and no CJK: a path or a command.
_UNBREAKABLE_RUN = re.compile(r"[^\s" + _CJK_RANGES + r"]{17,}")


def _breakable(text: str) -> str:
    """Let a word-wrapped label break a long run with no break point (a path or
    a command) after any character, by inserting zero-width spaces for display
    only. A label never breaks inside such a run, so it would otherwise widen
    the bubble past its maximum and be cut off. Other text is left as is.
    Copying from the bubble strips them again (_Bubble.copy_selection)."""
    return _UNBREAKABLE_RUN.sub(lambda match: _ZWSP.join(match.group()), text)


class _Bubble(QLabel):
    """单条消息气泡。role: 'user' | 'assistant'。

    浮动形态下气泡直接压在桌面上,底色必须不透明、边缘要有轮廓,
    否则落在浅色壁纸上会糊成一片。
    """

    def __init__(self, text: str, role: str, *, verbatim: bool = False) -> None:
        # 先以空文本初始化:下面的 setText override 要用到 _role,
        # 而 super().__init__(text) 会在它赋值前就触发一次 setText。
        super().__init__("")
        self._role = role
        # verbatim：确认问题，内容是要授权的原文（命令、路径），一个字都不剥。
        self._verbatim = verbatim
        self._raw = ""
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setMaximumWidth(300)  # 约占整栏 75%,和参考图的气泡比例一致
        pal = current_palette()
        if role == "user":
            self.setStyleSheet(
                f"background:{pal['brand']}; color:#ffffff; padding:8px 14px;"
                "border-radius:15px; font-size:13px;"
                f"border:1px solid {pal['brand']};"
            )
        else:
            self.setStyleSheet(
                f"background:{pal['bg']}; color:{pal['ink']}; padding:9px 14px;"
                "border-radius:15px; font-size:13px;"
                f"border:1px solid {pal['border']};"
            )
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        """流式/默认路径：显示**纯文本**，只剥掉 markdown 记号。

        流式时每 45ms 就会调一次 setText(全文)，这条路径必须便宜，所以不走
        富文本。完成时由 set_rich() 升级为受控 HTML。

        强制回到 PlainText 是必须的：同一气泡可能在 set_rich 之后被重新用于
        下一段流式（要求修正时复用气泡），富文本格式会残留。
        """
        self._raw = str(text or "")
        self.setTextFormat(Qt.TextFormat.PlainText)
        if self._verbatim:
            # 不剥 markdown；长命令、长路径没有空格也要能折行，否则撑出气泡外
            super().setText(_breakable(self._raw))
        elif self._role == "assistant":
            super().setText(clean_markdown_for_display(self._raw))
        else:
            # 用户自己打的字原样保留，剥掉等于改了他的输入
            super().setText(self._raw)

    def set_rich(self, text: str) -> None:  # noqa: N802
        """完成态：按受控富文本渲染（粗体/列表/标题/代码块）。

        安全边界：markdown_to_html 先转义再拼标签，所以模型吐出的 <div> 这类
        内容仍以字面文本显示。
        """
        self._raw = str(text or "")
        if self._role != "assistant":
            self.setText(self._raw)
            return
        self.setTextFormat(Qt.TextFormat.RichText)
        super().setText(markdown_to_html(self._raw))

    def plain_text(self) -> str:
        """气泡内容的纯文本投影（供测试/复制，与显示无关）。"""
        if self._role == "assistant" and not self._verbatim:
            return clean_markdown_for_display(self._raw)
        return self._raw

    def copy_selection(self) -> None:
        """复制选中的文字，去掉为折行插入的零宽空格：粘进终端的命令必须和原文一致。"""
        if self.hasSelectedText():
            QApplication.clipboard().setText(self.selectedText().replace(_ZWSP, ""))

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self._verbatim and event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if not self._verbatim:
            super().contextMenuEvent(event)
            return
        menu = create_styled_menu(self)
        copy = menu.addAction("复制")
        copy.setEnabled(self.hasSelectedText())
        copy.triggered.connect(self.copy_selection)
        select_all = menu.addAction("全选")
        select_all.triggered.connect(lambda: self.setSelection(0, len(self.text())))
        menu.exec(event.globalPos())


class ChatPanel(QWidget):
    """内嵌聊天面板。可被 PetWindow 在展开时加入布局。"""

    animation_requested = Signal(str)
    emotion_detected = Signal(str)  # LLM 回复开头的 [情绪] 标记 → Live2D 表情
    reply_finished = Signal(str)  # 完整回复文本(已剥情绪标记),用于 TTS 朗读
    voice_recording_started = Signal()  # 通知外层停止 TTS，避免录到桌宠自己的声音
    collapse_requested = Signal()  # 用户点「收起」:window_pet 据此收起聊天、回全身立绘
    settings_requested = Signal()  # 用户点「⚙」:打开 Web 管理后台(与托盘同一入口)
    # 内容变化后建议的可视高度(未封顶)。window_pet 据此自动长高，
    # 让长回复尽量一屏装下，不用上下翻。
    preferred_height_changed = Signal(int)

    def __init__(self, mode: str = "default", *, harness) -> None:
        super().__init__()
        self._mode = "default"
        self._messages: list[dict] = []
        self._inflight_images: list = []
        self._last_failed_images: list = []
        # The app passes the shared Harness; the panel never imports the agent package.
        self._conversation = ConversationBridge(channel='pet', harness=harness)
        self._busy = False
        self._status_text = ""
        self._active_model_label: str | None = None
        self._cur_bubble: _Bubble | None = None
        self._cur_text = ""
        self._last_failed_user: str | None = None
        self._error_action_widget: QWidget | None = None
        self._cancel_event: threading.Event | None = None
        # 语音交互（确认、常驻监听、打断、续聊、续说合并）的状态与分支在 VoiceFlow；
        # 这里只提供麦克风设备、定时器和界面效果。
        listen_timer = QTimer(self)
        listen_timer.setSingleShot(True)
        merge_timer = QTimer(self)
        merge_timer.setSingleShot(True)
        confirm_timer = QTimer(self)
        confirm_timer.setInterval(400)
        self._voice = VoiceFlow(
            ui=VoiceUi(
                set_status=self._set_status,
                sync_controls=self._sync_input_enabled,
                focus_input=lambda: self.input.setFocus(),
                is_busy=lambda: self._busy,
                send=lambda text: self._send_text(text, render_user=True),
                restore_input=lambda text: self.input.setPlainText(text),
                show_question=self._show_confirm_question,
                close_question=self._close_confirm_actions,
                show_answer=self._show_confirm_answer,
                voice_started=self.voice_recording_started.emit,
                show_recording=self._show_mic_recording,
                show_input_mode=self._show_input_mode,
            ),
            config=lambda: load_app_config(),
            make_device=self._make_speech_input,
            confirmations=lambda: self._conversation,
            listen_timer=listen_timer,
            merge_timer=merge_timer,
            confirm_timer=confirm_timer,
        )
        listen_timer.timeout.connect(self._voice.start_listening)
        merge_timer.timeout.connect(self._voice.flush_merge)
        confirm_timer.timeout.connect(self._voice.tick_confirm)
        # 情绪标记流式剥离:标记在最前几个 delta 里,先缓冲到能判定再上屏
        self._emotion_enabled = False
        self._emo_pending = False
        self._emo_buf = ""
        # 流式合帧:delta 只累积,45ms 定时器统一 setText+滚动(见 _append_delta)
        self._stream_dirty = False
        self._stream_paint_timer = QTimer(self)
        self._stream_paint_timer.setInterval(45)
        self._stream_paint_timer.timeout.connect(self._flush_stream_paint)
        # 自适应高度：延迟到布局跑完后算，避免报出未布局的虚高值
        self._height_dirty = False
        self._height_timer = QTimer(self)
        self._height_timer.setInterval(16)
        self._height_timer.timeout.connect(self._flush_preferred_height)
        # 气泡是临时展示层：旧气泡和超时气泡淡出，但消息本身仍留在滚动历史中。
        self._bubble_effects: dict[QWidget, QGraphicsOpacityEffect] = {}
        self._bubble_fade_timers: dict[QWidget, QTimer] = {}
        self._bubble_animations: dict[QWidget, QPropertyAnimation] = {}
        self._history_browsing = False
        self._history_idle_timer = QTimer(self)
        self._history_idle_timer.setSingleShot(True)
        self._history_idle_timer.setInterval(CHAT_BUBBLE_TIMEOUT_MS)
        self._history_idle_timer.timeout.connect(self._expire_history_browsing)
        self._signals = _Signals()
        self._signals.delta.connect(self._append_delta)
        self._signals.reset.connect(self._reset_response)
        self._signals.fallback.connect(self._on_model_fallback)
        self._signals.done.connect(self._on_done)
        self._signals.failed.connect(self._on_failed)
        self._signals.confirm.connect(self._on_confirm_request)
        self._build_ui()
        # 常驻听要建 QAudioSource,别和首帧抢主线程。
        self._voice.schedule_listening(4000)

    def set_emotion_enabled(self, enabled: bool) -> None:
        """立绘支持表情时开启(window_pet 在构造后按 sprite 能力设置)。"""
        self._emotion_enabled = bool(enabled)

    def _build_ui(self) -> None:
        self.setStyleSheet("background:transparent;")
        # 整个面板都收拖拽:消息区被 PetWindow 重挂到立绘上方后,拖到那里
        # 也要能导入(dropEvent 在面板上处理)
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # —— 消息滚动区（浮动形态：不画底、不画框、滚动条隐形）——
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        # 气泡直接浮在桌面上,所以容器必须完全透明——一有底色就又变回
        # 那个盖住桌宠的深色盒子。可读性由气泡自身的不透明底色保证。
        self.scroll.setStyleSheet(
            "QScrollArea{background:transparent;border:none;}"
            "QScrollArea > QWidget > QWidget{background:transparent;}"
            "QScrollBar:vertical{background:transparent;width:4px;margin:0;}"
            "QScrollBar::handle:vertical{background:rgba(255,255,255,55);"
            "border-radius:2px;min-height:24px;}"
            "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}"
            "QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{background:transparent;}"
        )
        self.scroll.viewport().setStyleSheet("background:transparent;")
        self.msg_container = QWidget()
        self.msg_container.setStyleSheet("background:transparent;")
        self.msg_layout = QVBoxLayout(self.msg_container)
        self.msg_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        self.msg_layout.setContentsMargins(2, 2, 2, 2)
        self.msg_layout.setSpacing(7)
        # 弹簧放**最上面**:消息不够撑满时整体沉到底,最新一条紧贴着立绘头顶
        # (参考图就是这个观感)。放最下面的话气泡会吊在顶部,和立绘之间空一大块。
        self.msg_layout.addStretch(1)
        self.scroll.setWidget(self.msg_container)
        # 滚动范围在 Qt 完成换行/布局后才更新，不能只依赖一次 singleShot。
        self.scroll.verticalScrollBar().rangeChanged.connect(self._scroll_range_changed)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scroll_value_changed)
        self.scroll.installEventFilter(self)
        self.scroll.viewport().installEventFilter(self)
        self.msg_container.installEventFilter(self)
        self.scroll.verticalScrollBar().sliderPressed.connect(self._begin_history_browsing)
        self.scroll.verticalScrollBar().sliderReleased.connect(self._end_history_browsing)
        # PetWindow 会把消息滚动区整体重挂到立绘上方。
        # 直接使用滚动区，聊天记录始终显示为可滚动的多条消息流。
        self.messages_area = self.scroll
        layout.addWidget(self.messages_area, 1)

        # —— 页脚：二次元对话框 / Galgame 铭牌风（骑边铭牌 + 圆形微钮 + 一体化对话底板）——
        self.footer = QWidget()
        self.footer.setStyleSheet("background:transparent;")
        footer_layout = QVBoxLayout(self.footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(0)

        pal = current_palette()
        circle_btn_qss = (
            f"QPushButton{{background:{pal['bg']}; color:{pal['muted']};"
            f"border:1px solid {pal['border']}; border-radius:12px; padding:0px;"
            "font-size:11px; font-weight:600;}"
            f"QPushButton:hover{{background:{pal['brand_fill']}; color:{pal['brand_ink']};"
            f"border-color:{pal['brand_line']};}}"
            "QPushButton::menu-indicator{image:none; width:0;}"
        )
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 2, 0)
        status_row.setSpacing(5)

        self.nameplate = QWidget()
        self.nameplate.setObjectName("vnNameplate")
        self.nameplate.setCursor(Qt.CursorShape.PointingHandCursor)
        self.nameplate.setStyleSheet(
            f"QWidget#vnNameplate{{background:{pal['brand_fill']};"
            f"border-top:1.5px solid {pal['brand_line']};"
            f"border-left:1.5px solid {pal['brand_line']};"
            f"border-right:1.5px solid {pal['brand_line']};"
            "border-bottom:none;"
            "border-top-left-radius:11px; border-top-right-radius:11px;"
            "border-bottom-left-radius:0px; border-bottom-right-radius:0px;}}"
            f"QWidget#vnNameplate:hover{{border-color:{pal['brand']};}}"
        )
        self.nameplate.setMaximumWidth(246)
        self.nameplate.mouseReleaseEvent = (
            lambda ev: self._open_model_popover()
            if ev.button() == Qt.MouseButton.LeftButton
            else None
        )
        plate_row = QHBoxLayout(self.nameplate)
        plate_row.setContentsMargins(9, 4, 10, 3)
        plate_row.setSpacing(5)

        self.name_tag = QLabel(f"● {self._assistant_display_name()}")
        self.name_tag.setStyleSheet(
            f"QLabel{{color:{pal['brand_ink']}; font-size:11px; font-weight:700; background:transparent; border:none;}}"
        )
        self.name_tag.setWordWrap(False)
        self.name_tag.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        plate_row.addWidget(self.name_tag, 0)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet(
            f"QLabel{{color:{pal['muted']}; font-size:10.5px; background:transparent; border:none;}}"
        )
        self.status_label.setWordWrap(False)
        self.status_label.setMaximumWidth(175)
        self.status_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        plate_row.addWidget(self.status_label, 1)
        status_row.addWidget(self.nameplate, 0, Qt.AlignmentFlag.AlignBottom)
        status_row.addStretch(1)

        # 保留原有属性契约供单测/外部访问，统一挂载于隐藏宿主避免挤占可视栏宽
        self._legacy_btn_host = QWidget(self)
        self._legacy_btn_host.hide()
        self.model_btn = QPushButton("模型", self._legacy_btn_host)
        self.model_btn.setToolTip("切换默认聊天模型；新一轮对话生效")
        self.model_menu = create_styled_menu(self)
        self.model_menu.setTitle("切换模型")
        self.model_menu.aboutToShow.connect(self._populate_model_menu)
        self.model_btn.setMenu(self.model_menu)
        self.history_btn = QPushButton("历史", self._legacy_btn_host)
        self.history_btn.clicked.connect(self._open_chat_history)
        self.clear_btn = QPushButton("清空", self._legacy_btn_host)
        self.clear_btn.setVisible(False)
        self.clear_btn.clicked.connect(self._clear_messages)
        self.settings_btn = QPushButton("⚙", self._legacy_btn_host)
        self.settings_btn.setToolTip("打开设置")
        self.settings_btn.clicked.connect(self.settings_requested.emit)

        action_wrap = QWidget()
        action_wrap.setStyleSheet("background:transparent;")
        action_row = QHBoxLayout(action_wrap)
        action_row.setContentsMargins(0, 0, 0, 4)
        action_row.setSpacing(5)

        self.retry_btn = QPushButton("重试")
        self.retry_btn.setFixedHeight(24)
        self.retry_btn.clicked.connect(self._retry_last)
        self.retry_btn.setVisible(False)
        self.retry_btn.setStyleSheet(
            f"QPushButton{{background:{pal['bg']}; color:#d99b26;"
            "border:1px solid #d99b26; border-radius:12px; padding:0px 9px; font-size:11px; font-weight:600;}"
            f"QPushButton:hover{{background:{pal['hover']};}}"
        )
        action_row.addWidget(self.retry_btn)

        self.expand_btn = QPushButton("↑")
        self.expand_btn.setFixedSize(24, 24)
        self.expand_btn.setToolTip("显示较早的消息，之后可以在消息区滚动查看")
        self.expand_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.expand_btn.clicked.connect(self._begin_history_browsing)
        self.expand_btn.setStyleSheet(circle_btn_qss)
        action_row.addWidget(self.expand_btn)

        self.more_btn = QPushButton("•••")
        self.more_btn.setFixedSize(24, 24)
        self.more_btn.setToolTip("模型切换、闲聊记录与设置")
        self.more_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.more_btn.setStyleSheet(circle_btn_qss)
        self.more_menu = create_styled_menu(self.more_btn)
        self.more_menu.addMenu(self.model_menu)
        act_hist = self.more_menu.addAction("闲聊历史记录…")
        act_hist.triggered.connect(self._open_chat_history)
        self._more_clear_action = self.more_menu.addAction("清空当前对话")
        self._more_clear_action.triggered.connect(self._clear_messages)
        self.more_menu.addSeparator()
        act_cfg = self.more_menu.addAction("设置…")
        act_cfg.triggered.connect(self.settings_requested.emit)
        self.more_menu.aboutToShow.connect(
            lambda: self._more_clear_action.setEnabled(bool(self._messages) and not self._busy)
        )
        self._active_popover = None
        self.more_btn.clicked.connect(self._open_more_popover)
        action_row.addWidget(self.more_btn)

        self.collapse_btn = QPushButton("×")
        self.collapse_btn.setFixedSize(24, 24)
        self.collapse_btn.setToolTip("收起聊天框，回到全身立绘（双击立绘可再打开）")
        self.collapse_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.collapse_btn.clicked.connect(self.collapse_requested.emit)
        self.collapse_btn.setStyleSheet(circle_btn_qss)
        action_row.addWidget(self.collapse_btn)
        status_row.addWidget(action_wrap, 0, Qt.AlignmentFlag.AlignBottom)
        footer_layout.addLayout(status_row)

        # —— 二次元对话框底板：左上直角承接铭牌，其余三角柔滑圆角 ——
        self.input_bar = QWidget()
        self.input_bar.setObjectName("inputBar")
        self.input_bar.setStyleSheet(
            f"QWidget#inputBar{{background:{pal['bg']};"
            f"border:1.5px solid {pal['brand_line']};"
            "border-top-left-radius:0px; border-top-right-radius:16px;"
            "border-bottom-left-radius:16px; border-bottom-right-radius:16px;}}"
        )
        bar = QHBoxLayout(self.input_bar)
        bar.setContentsMargins(13, 5, 6, 5)
        bar.setSpacing(4)
        self.input = _Composer()
        self.input.send_requested.connect(self._send)
        self.input.escape_pressed.connect(self.collapse_requested.emit)
        self.input.files_dropped.connect(self.handle_dropped_files)
        self.input.image_pasted.connect(self._on_image_pasted)
        self.input.textChanged.connect(self._sync_send_enabled)
        self.input.setStyleSheet(
            f"QPlainTextEdit{{background:transparent; color:{pal['ink']};"
            "border:none; padding:0; font-size:12.5px;}"
            "QScrollBar:vertical{background:transparent;width:0;}"
        )
        bar.addWidget(self.input, 1)
        self.mic_btn = QPushButton("🎙")
        self.mic_btn.setFixedSize(30, 30)
        self.mic_btn.setToolTip("点击开始说话；停顿约 1 秒自动识别，再点可提前结束")
        self.mic_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mic_btn.clicked.connect(self._voice.toggle_mic)
        self.mic_btn.setStyleSheet(
            f"QPushButton{{background:transparent;color:{pal['brand']};border:none;"
            "border-radius:15px;font-size:14px;}"
            f"QPushButton:hover{{background:{pal['hover']};}}"
            f"QPushButton:disabled{{color:{pal['muted']};}}"
        )
        bar.addWidget(self.mic_btn)
        self.send_btn = QPushButton("↑")
        self.send_btn.setFixedSize(30, 30)
        self.send_btn.setToolTip("发送（Enter）")
        self.send_btn.clicked.connect(self._send)
        self.send_btn.setStyleSheet(
            f"QPushButton{{background:{pal['brand']}; color:#ffffff;"
            "border:none; border-radius:15px; font-size:15px; font-weight:700;}"
            f"QPushButton:disabled{{background:{pal['bg_soft']}; color:{pal['muted']};}}"
        )
        bar.addWidget(self.send_btn)
        footer_layout.addWidget(self.input_bar)
        # 粘贴图片后的待发提示条：没有它用户不知道自己到底粘上了没有。
        self._pending_images: list = []
        self.image_chip = QWidget()
        chip_row = QHBoxLayout(self.image_chip)
        chip_row.setContentsMargins(4, 0, 4, 2)
        chip_row.setSpacing(6)
        self.image_chip_label = QLabel("")
        self.image_chip_label.setStyleSheet(
            "color:#c8cede; font-size:11px; background:transparent;"
        )
        self.image_chip_clear = QPushButton("移除")
        self.image_chip_clear.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.image_chip_clear.setStyleSheet(
            "QPushButton{background:rgba(37,41,54,215); color:#aeb5c8;"
            "border:none; border-radius:8px; padding:2px 8px; font-size:11px;}"
            "QPushButton:hover{background:rgba(48,54,70,235); color:#f2f3f8;}"
        )
        self.image_chip_clear.clicked.connect(self._clear_pending_images)
        chip_row.addWidget(self.image_chip_label, 1)
        chip_row.addWidget(self.image_chip_clear)
        self.image_chip.setVisible(False)
        footer_layout.addWidget(self.image_chip)
        layout.addWidget(self.footer)
        self._set_status("就绪")
        self._sync_send_enabled()

    # —— 对话循环 ——

    def focus_input(self) -> None:
        self.input.setFocus()

    def submit_text(self, text: str) -> bool:
        """供麦克风等外部输入直接发送。忙碌/空文本时返回 False。"""
        return self._voice.submit(text)

    # —— 语音：状态与分支在 VoiceFlow，这里只有 Qt 侧的效果 ——

    def _on_confirm_request(self, interaction: object, box: dict, evt: threading.Event) -> None:
        """UI 线程：收到 worker 的确认请求 → 显示带「允许 / 拒绝」按钮的问题。"""
        self._voice.begin_confirm(interaction, box, evt)

    def _show_confirm_question(self, question: str) -> None:
        self._add_bubble(question, "assistant", verbatim=True)
        self._add_confirm_actions()
        # 回复占位气泡「▍」在发消息时就建好了,排在问题上面;工具跑完最终回复
        # 会填进那个占位——用户看到的顺序就成了「结果 → 可以吗? → 可以」,
        # 像是问完才答。占位还空着就把它挪到问题后面,顺序才对得上时间线。
        if self._cur_bubble is not None and not self._cur_text:
            self._move_bubble_to_end(self._cur_bubble)
        self._scroll_to_bottom()

    def _add_confirm_actions(self) -> None:
        """问题气泡下方的按钮行；只对当前这次确认有效，结束后由 _close_confirm_actions 失效。"""
        self._close_confirm_actions()
        row = QWidget()
        row.setStyleSheet("background:transparent;")
        layout = QGridLayout(row)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(6)
        layout.setColumnStretch(2, 1)
        buttons = []
        if self._voice.scoped_confirmation:
            actions = (("仅本次", True, "#9be3b4"), ("拒绝", False, "#f2a3a3"),
                       ("本会话允许", "approve_session", "#9be3b4"),
                       ("保存为工作区规则", "approve_workspace", "#9be3b4"))
        else:
            actions = (("允许", True, "#9be3b4"), ("拒绝", False, "#f2a3a3"))
        for index, (label, approved, color) in enumerate(actions):
            button = QPushButton(label)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(
                f"QPushButton{{background:rgba(37,41,54,235); color:{color};"
                "border:1px solid rgba(255,255,255,40); border-radius:10px;"
                "padding:4px 14px; font-size:12px;}"
                "QPushButton:hover{background:rgba(52,58,75,245);}"
                "QPushButton:disabled{color:#6b7180; border-color:rgba(255,255,255,18);}"
            )
            button.clicked.connect(lambda _checked=False, value=approved: self._answer_confirm(value))
            layout.addWidget(button, index // 2, index % 2)
            buttons.append(button)
        self.msg_layout.addWidget(row)
        self._confirm_buttons = buttons

    def _answer_confirm(self, approved: bool | str) -> None:
        if not self._voice.answer_confirm(approved):
            self._set_status("这次确认已经结束，点击没有生效")
        self._scroll_to_bottom()

    def _close_confirm_actions(self) -> None:
        for button in getattr(self, "_confirm_buttons", ()):
            button.setEnabled(False)
        self._confirm_buttons = []

    def _show_confirm_answer(self, text: str) -> None:
        self._add_bubble(text, "user")
        self._scroll_to_bottom()

    def _make_speech_input(self):
        from personai.speech.speech_input import SpeechInput

        speech = SpeechInput(self)
        speech.recording_changed.connect(self._voice.on_recording_changed)
        speech.recognizing_changed.connect(self._voice.on_recognizing_changed)
        speech.voice_detected.connect(self.voice_recording_started.emit)
        speech.transcribed.connect(self._voice.on_transcribed)
        speech.failed.connect(self._voice.on_failed)
        return speech

    def shutdown(self) -> None:
        """Stop microphone and deferred callbacks before application exit."""
        if getattr(self, "_shutting_down", False):
            return
        self._shutting_down = True
        for name in ("_stream_paint_timer", "_history_idle_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                timer.stop()
        for timer in self._bubble_fade_timers.values():
            timer.stop()
        for animation in self._bubble_animations.values():
            animation.stop()
        self._voice.shutdown()
        if self._cancel_event is not None:
            self._cancel_event.set()

    def on_tts_state(self, speaking: bool) -> None:
        """桌宠开口/闭嘴时由 window_pet 调用；监听策略见 VoiceFlow.on_tts_state。"""
        self._voice.on_tts_state(speaking)

    def set_speech_suspended(self, suspended: bool) -> None:
        """桌宠朗读期间暂停常驻监听，结束后自动恢复。"""
        self._voice.set_suspended(suspended)

    def _show_mic_recording(self, recording: bool) -> None:
        pal = current_palette()
        self.mic_btn.setText("■" if recording else "🎙")
        if recording:
            style = (
                "QPushButton{background:#dc4c42;color:#ffffff;border:none;"
                "border-radius:15px;font-size:13px;}"
                "QPushButton:hover{background:#e55b52;}"
            )
        else:
            style = (
                f"QPushButton{{background:transparent;color:{pal['brand']};border:none;"
                "border-radius:15px;font-size:14px;}"
                f"QPushButton:hover{{background:{pal['hover']};}}"
                f"QPushButton:disabled{{color:{pal['muted']};}}"
            )
        self.mic_btn.setStyleSheet(style)

    def _show_input_mode(self, typed: bool) -> None:
        self.mic_btn.setToolTip(
            "当前使用文字输入；点击麦克风重新开启语音输入" if typed
            else "点击开始说话；停顿约 1 秒自动识别，再点可提前结束"
        )

    def _add_bubble(self, text: str, role: str, *, verbatim: bool = False) -> _Bubble:
        # 浮动形态不放「你 / AI」标签:气泡靠左右对齐和配色区分就够了,
        # 多一行小字会让浮在桌面上的气泡显得杂乱。
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        bubble = _Bubble(text, role, verbatim=verbatim)
        if role == "user":
            row.addStretch(1)
            row.addWidget(bubble)
        else:
            row.addWidget(bubble)
            row.addStretch(1)
        wrapper = QWidget()
        wrapper.setStyleSheet("background:transparent;")
        wrapper.setLayout(row)
        row.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        # 弹簧固定在 index 0,新气泡一律追加到末尾
        self.msg_layout.addWidget(wrapper)
        self._register_bubble(bubble)
        # 默认只让最近两条气泡停留在桌宠附近；更早记录滚轮上翻时会恢复显示。
        self._fade_excess_bubbles()
        self.clear_btn.setVisible(True)
        self._scroll_to_bottom()
        self._emit_preferred_height()
        return bubble

    def _register_bubble(self, bubble: _Bubble) -> None:
        effect = QGraphicsOpacityEffect(bubble)
        effect.setOpacity(1.0)
        bubble.setGraphicsEffect(effect)
        self._bubble_effects[bubble] = effect
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(CHAT_BUBBLE_TIMEOUT_MS)
        timer.timeout.connect(lambda b=bubble: self._fade_bubble(b))
        if not self._busy:
            timer.start()
        self._bubble_fade_timers[bubble] = timer

    def _fade_bubble(self, bubble: QWidget, duration: int = CHAT_BUBBLE_FADE_MS) -> None:
        effect = self._bubble_effects.get(bubble)
        if effect is None:
            return
        if self._history_browsing or self._busy or self._voice.confirm_pending or self._voice.tts_speaking:
            # A timeout during reading/generation must not consume the only chance to fade.
            self._bubble_fade_timers[bubble].start()
            return
        if effect.opacity() <= 0.01:
            return
        old = self._bubble_animations.pop(bubble, None)
        if old is not None:
            old.stop()
            old.deleteLater()
        animation = QPropertyAnimation(effect, b"opacity", self)
        animation.setDuration(max(0, int(duration)))
        animation.setStartValue(effect.opacity())
        animation.setEndValue(0.0)
        animation.setEasingCurve(QEasingCurve.Type.InOutQuad)
        animation.finished.connect(lambda b=bubble: self._bubble_animations.pop(b, None))
        animation.finished.connect(animation.deleteLater)
        self._bubble_animations[bubble] = animation
        animation.start()

    def _move_bubble_to_end(self, bubble: _Bubble) -> None:
        """把某条气泡(连同它的对齐容器)挪到消息流末尾,不重建、不丢淡出效果。"""
        wrapper = bubble.parentWidget()
        if wrapper is None:
            return
        for i in range(self.msg_layout.count()):
            item = self.msg_layout.itemAt(i)
            if item is not None and item.widget() is wrapper:
                self.msg_layout.takeAt(i)
                self.msg_layout.addWidget(wrapper)
                return

    def _fade_excess_bubbles(self) -> None:
        if self._history_browsing:
            return
        bubbles: list[_Bubble] = []
        for i in range(1, self.msg_layout.count()):
            item = self.msg_layout.itemAt(i)
            wrapper = item.widget() if item is not None else None
            bubble = wrapper.findChild(_Bubble) if wrapper is not None else None
            if bubble is not None:
                bubbles.append(bubble)
        for bubble in bubbles[:-2]:
            self._fade_bubble(bubble, CHAT_BUBBLE_FADE_MS)

    def _on_scroll_value_changed(self, value: int) -> None:
        # 用户向上翻历史时，把透明气泡恢复出来；回到底部后再保持最近两条展示。
        bar = self.scroll.verticalScrollBar()
        if value < bar.maximum():
            self._begin_history_browsing()
        else:
            self._end_history_browsing()

    def _begin_history_browsing(self) -> None:
        self._history_browsing = True
        self._history_idle_timer.start()
        self._restore_bubbles()

    def _expire_history_browsing(self) -> None:
        if self._busy or self._voice.confirm_pending or self._voice.tts_speaking:
            self._history_idle_timer.start()
            return
        self._history_browsing = False
        for bubble in self._bubble_effects:
            self._fade_bubble(bubble)

    def _end_history_browsing(self) -> None:
        bar = self.scroll.verticalScrollBar()
        self._history_browsing = bar.value() < bar.maximum()
        if not self._history_browsing:
            self._history_idle_timer.stop()
            self._fade_excess_bubbles()

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Wheel and not getattr(self, "_shutting_down", False):
            if watched in {self.scroll, self.scroll.viewport(), self.msg_container}:
                delta = event.angleDelta().y() or event.pixelDelta().y()
                if delta > 0:
                    self._begin_history_browsing()
                elif delta < 0:
                    bar = self.scroll.verticalScrollBar()
                    if bar.value() >= bar.maximum():
                        self._end_history_browsing()
        return super().eventFilter(watched, event)

    def _restore_bubbles(self) -> None:
        for bubble, effect in self._bubble_effects.items():
            animation = self._bubble_animations.pop(bubble, None)
            if animation is not None:
                animation.stop()
                animation.deleteLater()
            effect.setOpacity(1.0)
            bubble.setVisible(True)
            if not self._busy:
                self._bubble_fade_timers[bubble].start()

    def _scroll_to_bottom(self) -> None:
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))

    # —— 自适应高度 ——
    # 默认只开一屏（CHAT_DEFAULT_H 约 170px），一条中等长度的回复就得上下翻。
    # 这里把“最近几条气泡真正占多高”报给 window_pet，由它夹在
    # [CHAT_MIN_H, 屏高×0.55] 里自动长高，让最后一条回复尽量完整落在可视区。
    def _preferred_view_height(self) -> int:
        viewport_w = self.scroll.viewport().width()
        if viewport_w <= 0:
            viewport_w = 356  # 还没显示过，用栏宽估
        heights: list[int] = []
        for index in range(self.msg_layout.count() - 1, -1, -1):
            item = self.msg_layout.itemAt(index)
            wrapper = item.widget() if item is not None else None
            if wrapper is None:
                continue
            bubble = wrapper.findChild(_Bubble)
            if bubble is None:
                continue
            # 用 heightForWidth 而不是 height()：后者要等下一次布局才更新，
            # 流式/富文本刚设完就会报出上一版的旧高度（少一截，长回复装不下）。
            width = min(bubble.maximumWidth(), max(120, viewport_w - 4))
            heights.append(max(0, int(bubble.heightForWidth(width))))
            if len(heights) >= _AUTO_GROW_BUBBLES:
                break
        if not heights:
            return 0
        margins = self.msg_layout.contentsMargins()
        return (
            sum(heights)
            + self.msg_layout.spacing() * (len(heights) - 1)
            + margins.top()
            + margins.bottom()
        )

    def _emit_preferred_height(self) -> None:
        """请求重算可视高度。

        不在调用点当场算：刚 addWidget 时控件还没走过布局，height() 是旧值、
        sizeHint() 可能是容器高度，两者都会报出一个荒唐的大数。推到下一轮
        事件循环里算，才能拿到真实高度。
        """
        self._height_dirty = True
        if not self._height_timer.isActive():
            self._height_timer.start()

    def _flush_preferred_height(self) -> None:
        if not self._height_dirty:
            return
        self._height_dirty = False
        if getattr(self, "_shutting_down", False):
            return
        self.preferred_height_changed.emit(self._preferred_view_height())

    def _scroll_range_changed(self, minimum: int, maximum: int) -> None:
        self.scroll.verticalScrollBar().setValue(maximum)

    def _open_chat_history(self) -> None:
        """Keep ordinary pet conversation history available outside the workspace."""
        if self._busy:
            self._set_status("本轮对话结束后再打开历史记录")
            return
        try:
            history = self._conversation.history(limit=200)
        except Exception as exc:  # noqa: BLE001
            _log.warning("读取桌宠闲聊历史失败", exc_info=True)
            self._set_status("读取闲聊历史失败，请稍后重试")
            return

        # 面板自身不在桌宠窗口树里（PetWindow 只挪走了消息区和页脚），self.window()
        # 是隐藏的面板；它的 background:transparent 会层叠进对话框，变成黑底黑字。
        dialog = QDialog(self.footer.window())
        dialog.setWindowTitle("桌宠闲聊历史")
        dialog.setMinimumSize(420, 340)
        layout = QVBoxLayout(dialog)
        title = QLabel("这里仅显示桌宠日常对话，不会出现在工作台记录中。")
        title.setWordWrap(True)
        layout.addWidget(title)
        listing = QListWidget(dialog)
        listing.setAlternatingRowColors(True)
        for row in history:
            label = str(row.get("title") or "桌宠闲聊")
            updated = _local_time_label(str(row.get("updatedAt") or row.get("createdAt") or ""))
            count = int(row.get("messageCount") or 0)
            item = QListWidgetItem(f"{label}\n{updated} · {count} 条消息", listing)
            item.setData(Qt.ItemDataRole.UserRole, str(row.get("id") or ""))
        if not history:
            empty = QListWidgetItem("还没有保存的闲聊记录", listing)
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
        layout.addWidget(listing, 1)
        buttons = QHBoxLayout()
        delete_button = QPushButton("删除", dialog)
        delete_button.setEnabled(bool(history))
        buttons.addWidget(delete_button)
        buttons.addStretch(1)
        open_button = QPushButton("打开并继续", dialog)
        open_button.setEnabled(bool(history))
        close_button = QPushButton("关闭", dialog)
        buttons.addWidget(open_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        def open_selected(_item=None):
            item = listing.currentItem()
            session_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
            if session_id and self._load_chat_history(session_id):
                dialog.accept()

        def delete_selected():
            item = listing.currentItem()
            session_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
            if not session_id:
                return
            if self._delete_chat_history(session_id, dialog):
                listing.takeItem(listing.row(item))
                remaining = listing.count() > 0
                delete_button.setEnabled(remaining)
                open_button.setEnabled(remaining)

        delete_button.clicked.connect(delete_selected)
        open_button.clicked.connect(open_selected)
        listing.itemDoubleClicked.connect(open_selected)
        close_button.clicked.connect(dialog.reject)
        dialog.exec()

    def _delete_chat_history(self, session_id: str, parent: QWidget) -> bool:
        """确认后永久删除一条闲聊记录；返回是否已删除。运行中的会话不能删。"""
        answer = QMessageBox.question(
            parent, "删除闲聊记录",
            "确定删除这条闲聊记录吗？\n\n消息和这段对话留下的记忆会一起删除，无法恢复。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        try:
            result = self._conversation.delete(session_id)
        except Exception:  # noqa: BLE001
            _log.warning("删除桌宠闲聊历史失败", exc_info=True)
            self._set_status("删除失败，请稍后重试")
            return False
        reason = result.get("reason") if isinstance(result, dict) else ""
        if reason == "running":
            self._set_status("这段对话还在运行，停止后才能删除")
            return False
        if reason != "deleted":
            self._set_status("这条闲聊记录已不存在")
            return True
        if session_id == self._conversation.session_id:
            self._clear_messages()
        self._set_status("已删除这条闲聊记录")
        return True

    def _load_chat_history(self, session_id: str) -> bool:
        if self._busy:
            self._set_status("本轮对话结束后再打开历史记录")
            return False
        try:
            messages = self._conversation.history_messages(session_id, limit=500)
            session = self._conversation.get_session(session_id)
            if session is None:
                self._set_status("这条闲聊记录已不存在")
                return False
            title = str(session.get("title") or "桌宠闲聊")
            self._clear_messages()
            self._conversation.attach(session_id)
            for message in messages:
                role = str(message.get("role") or "")
                content = str(message.get("content") or "")
                if role not in {"user", "assistant"} or not content:
                    continue
                self._messages.append({"role": role, "content": content})
                bubble = self._add_bubble(content, role)
                if role == "assistant":
                    bubble.set_rich(content)
            self._set_status(f"已打开闲聊历史 · {title}")
            return True
        except Exception as exc:  # noqa: BLE001
            _log.warning("打开桌宠闲聊历史失败", exc_info=True)
            self._set_status("打开闲聊历史失败，请稍后重试")
            return False

    def _clear_messages(self) -> None:
        if self._busy:
            return
        self._voice.cancel_merge()
        self._history_browsing = False
        self._history_idle_timer.stop()
        for timer in self._bubble_fade_timers.values():
            timer.stop()
            timer.deleteLater()
        self._bubble_fade_timers.clear()
        for animation in self._bubble_animations.values():
            animation.stop()
            animation.deleteLater()
        self._bubble_animations.clear()
        self._bubble_effects.clear()
        self._messages.clear()
        self._conversation.reset()
        self._last_failed_user = None
        self._remove_error_action()
        self.retry_btn.setVisible(False)
        while self.msg_layout.count() > 1:
            # 从 index 1 开始拿:index 0 是顶部弹簧,清空时必须留着,
            # 否则下次消息又会吊回顶部
            item = self.msg_layout.takeAt(1)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self.clear_btn.setVisible(False)
        self._emit_preferred_height()  # 清空后自动收回到最小高度
        self._set_status("就绪")

    def handle_dropped_files(self, paths: list) -> None:
        """拖入 PDF/MD:预填「导入学习库，科目是 ？」,选中问号等用户敲科目名。

        面板自己、输入框、以及被 PetWindow 重挂到别处的消息区都会把拖拽
        转到这里。正在等工具确认时不抢输入框(那一句得留给「可以/不行」)。
        """
        picked = [str(p) for p in paths if str(p).strip()]
        if not picked or self._voice.confirm_pending:
            return
        text, start, length = build_import_prompt(picked)
        self._voice.select_typed()
        self.input.setPlainText(text)
        cursor = self.input.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(start + length, cursor.MoveMode.KeepAnchor)
        self.input.setTextCursor(cursor)
        self.input.setFocus()
        self._set_status("填上科目名后回车，我会把资料转进学习库")

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls() and dropped_study_paths(event.mimeData().urls()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = dropped_study_paths(event.mimeData().urls()) if event.mimeData().hasUrls() else []
        if paths:
            event.acceptProposedAction()
            self.handle_dropped_files(paths)
            return
        super().dropEvent(event)

    def _send(self) -> None:
        if getattr(self, "_shutting_down", False):
            return
        text = self.input.toPlainText().strip()
        if text and (not self._busy or self._voice.confirm_pending):
            self._voice.select_typed()
        # 待确认时优先当回答处理（此时按钮/Enter 不该触发「停止」）
        if text and self._voice.resolve_confirm(text):
            self.input.clear()
            return
        if self._busy:
            self._stop_current()
            return
        if not text and not self._pending_images:
            return
        self._voice.mark_typed_turn()
        self._send_text(text, render_user=True)

    # —— 粘贴图片（剪贴板里的位图，走附件存储，不进对话日志）——

    def _on_image_pasted(self, image: object) -> None:
        """UI 线程：把粘贴进来的图片落盘成一个不可变引用。"""
        if getattr(self, "_shutting_down", False) or self._busy:
            return
        if not isinstance(image, QImage) or image.isNull():
            return
        try:
            from personai.attachments import store as attachment_store

            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            image.save(buffer, "PNG")
            payload = bytes(buffer.data())
            buffer.close()
            ref = attachment_store.admit(
                payload, declared_media_type="image/png", name="粘贴的图片.png",
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning("粘贴图片失败: %s", exc)
            self._set_status(f"这张图片没法用：{exc}")
            return
        limit = 8
        if len(self._pending_images) >= limit:
            self._set_status(f"一条消息最多带 {limit} 张图片")
            return
        self._pending_images.append(ref)
        self._sync_image_chip()
        self._set_status(f"已附加 {len(self._pending_images)} 张图片，回车发送")

    def _clear_pending_images(self) -> None:
        self._pending_images = []
        self._sync_image_chip()

    def _sync_image_chip(self) -> None:
        count = len(self._pending_images)
        if count <= 0:
            self.image_chip.setVisible(False)
            return
        names = "、".join(
            (ref.name or ref.media_type.rsplit("/", 1)[-1])
            + f" {ref.width}×{ref.height}"
            for ref in self._pending_images[:3]
        )
        more = f" 等 {count} 张" if count > 3 else ""
        self.image_chip_label.setText(f"🖼 {names}{more}")
        self.image_chip.setVisible(True)

    def _send_text(self, text: str, *, render_user: bool, attachments: list | None = None) -> None:
        self._voice.release_for_turn()
        self.input.clear()
        self._remove_error_action()
        self.retry_btn.setVisible(False)
        self._last_failed_user = None
        self._cancel_event = threading.Event()
        # 图片在发送时才从待发区取走：发送失败重试要能带上同一批图。
        images = list(attachments if attachments is not None
                      else (getattr(self, "_pending_images", []) or []))
        self._clear_pending_images()
        self._inflight_images = images
        self._last_failed_images = images
        self._messages.append({"role": "user", "content": text})
        if render_user:
            shown = text
            if images:
                marker = f"🖼 {len(images)} 张图片"
                shown = f"{text}\n{marker}" if text else marker
            self._add_bubble(shown, "user")

        self._cur_text = ""
        self._emo_pending = True
        self._emo_buf = ""
        self._cur_bubble = self._add_bubble("▍", "assistant")
        self._fallback_to = ""
        self._set_busy(True)
        self._set_status("正在思考…")
        self.animation_requested.emit("thinking")
        threading.Thread(target=self._run_stream, args=(self._cancel_event,), daemon=True).start()

    def _retry_last(self) -> None:
        if self._busy or not self._last_failed_user:
            return
        self._send_text(
            self._last_failed_user, render_user=False,
            attachments=list(getattr(self, "_last_failed_images", []) or []),
        )

    def _stop_current(self) -> None:
        if not self._busy or self._cancel_event is None:
            return
        self._cancel_event.set()
        self.send_btn.setEnabled(False)
        self.send_btn.setText("⋯")  # 圆钮塞不下「停止中」,状态行里有完整文案
        self._set_status("正在停止…")
        self.animation_requested.emit("serious")

    def _remove_error_action(self) -> None:
        if self._error_action_widget is None:
            return
        for i in range(self.msg_layout.count()):
            item = self.msg_layout.itemAt(i)
            if item and item.widget() is self._error_action_widget:
                taken = self.msg_layout.takeAt(i)
                w = taken.widget()
                if w is not None:
                    w.deleteLater()
                break
        self._error_action_widget = None

    def _add_error_action(self) -> None:
        if self._last_failed_user is None:
            return
        self._remove_error_action()
        row = QWidget()
        row.setStyleSheet("background:transparent;")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(6)
        retry = QPushButton("重试上一条")
        retry.clicked.connect(self._retry_last)
        retry.setStyleSheet(
            "QPushButton{background:rgba(51,43,32,225); color:#f4d06f;"
            "border:1px solid rgba(255,255,255,34); border-radius:10px;"
            "padding:4px 10px; font-size:11px;}"
            "QPushButton:hover{background:rgba(65,53,35,240);}"
        )
        note = QLabel("上一条消息没有发送成功")
        note.setStyleSheet(
            "color:rgba(235,238,248,165); font-size:11px; background:transparent;"
        )
        layout.addWidget(retry)
        layout.addWidget(note)
        layout.addStretch(1)
        # 追加到末尾:弹簧在 index 0,末尾才是最新一条的位置
        self.msg_layout.addWidget(row)
        self._error_action_widget = row
        self._scroll_to_bottom()

    def _run_stream(self, cancel_event: threading.Event) -> None:
        """Desktop output adapter; all model/tool execution belongs to AgentHost."""
        try:
            last_user = next((m["content"] for m in reversed(self._messages)
                              if m["role"] == "user"), "")
            full, cancelled = self._conversation.run(
                last_user, cancel_event=cancel_event,
                on_delta=self._signals.delta.emit,
                notify_confirmation=self._signals.confirm.emit,
                emotion_enabled=self._emotion_enabled,
                via_voice=self._voice.last_input_via_voice,
                on_reset=self._signals.reset.emit,
                attachments=list(getattr(self, "_inflight_images", []) or []) or None,
                on_model_fallback=getattr(getattr(self._signals, "fallback", None), "emit", lambda _payload: None),
            )
            self._signals.done.emit(full, cancelled)
        except Exception as exc:
            self._signals.failed.emit(str(exc))

    def _on_model_fallback(self, payload) -> None:
        """Say which model answers this turn; the reply text itself is untouched."""
        if getattr(self, "_shutting_down", False) or not isinstance(payload, dict):
            return
        to = compact_label(str(payload.get("to") or ""), 34)
        if not to:
            return
        self._fallback_to = to
        self._active_model_label = to
        self._set_status(f"默认模型不可用，由 {to} 代答")

    def _reset_response(self) -> None:
        """A revised requirement starts a fresh response in the same bubble."""
        if getattr(self, "_shutting_down", False):
            return
        self._cur_text = ""
        self._emo_buf = ""
        self._emo_pending = True
        self._stream_dirty = True
        self._stream_paint_timer.start()

    # —— UI 更新（UI 线程）——

    def _append_delta(self, delta: str) -> None:
        if getattr(self, "_shutting_down", False):
            return
        # Legacy labels stay hidden even when the avatar has no expression support.
        if self._emo_pending:
            self._emo_buf += delta
            if emotion_mod.emotion_prefix_pending(self._emo_buf):
                return
            emotion, cleaned = emotion_mod.parse_leading_emotion(self._emo_buf)
            self._emo_pending = False
            self._emo_buf = ""
            if emotion and self._emotion_enabled:
                self.emotion_detected.emit(emotion)
            delta = cleaned
            if not delta:
                return
        self._cur_text += delta
        # 合帧上屏:每个 delta 都 setText(全文) + 滚动是 O(n²) 的富文本重排,
        # 长回复时把主线程占满,与 Live2D 30fps 渲染抢时间(表现为出字时
        # 桌宠动画卡顿)。改为只累积文本、置脏,由 45ms 定时器统一刷——
        # 肉眼 20fps 出字无感知差异,重排次数从「每 token 一次」降到每帧一次。
        self._stream_dirty = True
        if not self._stream_paint_timer.isActive():
            self._stream_paint_timer.start()

    def _flush_stream_paint(self) -> None:
        """定时器 tick:有新内容才真正 setText + 滚动。"""
        if not self._stream_dirty:
            return
        self._stream_dirty = False
        if self._cur_bubble:
            self._cur_bubble.setText(self._cur_text + "▍")
        self._scroll_to_bottom()
        self._emit_preferred_height()

    def _on_done(self, full: str, canceled: bool = False) -> None:
        if getattr(self, "_shutting_down", False):
            return
        self._stream_paint_timer.stop()
        self._stream_dirty = False
        self._voice.clear_confirm()  # worker 已结束，残留的待确认一律作废
        text = full or self._cur_text
        # 短回复可能整条都停在缓冲里;完成时统一兜底剥一次标记
        if text:
            emotion, cleaned = emotion_mod.parse_leading_emotion(text)
            if emotion and self._emotion_enabled and self._emo_pending:
                self.emotion_detected.emit(emotion)
            text = cleaned
        self._emo_pending = False
        self._emo_buf = ""
        if self._cur_bubble:
            self._cur_bubble.setText(text if text else "已停止")
            if text:
                # 完成时升为富文本:粗体/列表/标题/代码块恢复结构。
                # 流式期间不走这里——每 45ms 重排一篇 HTML 太贵。
                self._cur_bubble.set_rich(text)
        if text:
            self._messages.append({"role": "assistant", "content": text})
        self._cur_bubble = None
        self._cancel_event = None
        self._set_busy(False)
        self._scroll_to_bottom()
        self._emit_preferred_height()
        if canceled:
            self._set_status("已停止")
        else:
            self._voice.arm_reply_followup()
            hint = " · 可直接接着说" if self._voice.in_followup() else ""
            fallback_to = getattr(self, "_fallback_to", "")
            self._set_status(("已由 " + fallback_to + " 代答" if fallback_to else "已回复") + hint)
        # 兜底恢复常驻监听:TTS 开着时 on_tts_state 会接管门控,
        # TTS 关着时没有别人会把监听拉起来
        self._voice.schedule_listening(600)
        self.animation_requested.emit("serious" if canceled else "cheerful")
        if text and not canceled:
            self.reply_finished.emit(text)

    def _on_failed(self, err: str) -> None:
        if getattr(self, "_shutting_down", False):
            return
        self._stream_paint_timer.stop()
        self._stream_dirty = False
        self._voice.clear_confirm()
        if self._cancel_event is not None and self._cancel_event.is_set():
            self._on_done(self._cur_text, True)
            return
        if self._cur_bubble:
            self._cur_bubble.setText(f"[出错] {err}")
            self._cur_bubble.setStyleSheet(
                "background:#3a2428; color:#ff8080;"
                "padding:8px 13px; border-radius:14px; font-size:13px;"
                "border:1px solid rgba(184,81,81,220);"
            )
        if self._messages and self._messages[-1]["role"] == "user":
            self._last_failed_user = self._messages.pop()["content"]
        self._cur_bubble = None
        self._cancel_event = None
        self._set_busy(False)
        self._set_status("出错，可重试")
        self.retry_btn.setVisible(self._last_failed_user is not None)
        self._add_error_action()
        self.animation_requested.emit("serious")

    def _set_busy(self, busy: bool) -> None:
        if busy and not self._busy:
            self._active_model_label = self._model_status_label()
        elif not busy:
            self._active_model_label = None
        self._busy = busy
        for timer in self._bubble_fade_timers.values():
            timer.stop() if busy else timer.start()
        if not busy and self._history_browsing:
            self._history_idle_timer.start()
        # 胶囊条上的圆钮:发送 ↑ / 生成中可点停 ■
        self.send_btn.setText("■" if busy else "↑")
        self.send_btn.setToolTip("停止生成" if busy else "发送（Enter）")
        self._sync_input_enabled()
        self._sync_send_enabled()
        if not busy:
            if self.isVisible() and self.isActiveWindow():
                self.input.setFocus()
            self._voice.schedule_listening(500)

    def _sync_input_enabled(self) -> None:
        voice = self._voice
        background_recording = voice.recording and voice.background
        available = (
            not self._busy
            and not voice.recognizing
            and (not voice.recording or background_recording)
        )
        # 等待确认期间输入框保持可用：用户可以打字回答「可以/不行」
        if voice.confirm_pending:
            available = True
        self.input.setEnabled(available)
        self.clear_btn.setEnabled(available)
        self.mic_btn.setEnabled((not self._busy) and (not voice.recognizing))
        self._sync_send_enabled()

    def _sync_send_enabled(self) -> None:
        if not hasattr(self, "send_btn"):
            return
        if self._busy:
            stopping = self._cancel_event is not None and self._cancel_event.is_set()
            self.send_btn.setEnabled(not stopping)
            return
        blocking_recording = self._voice.recording and not self._voice.background
        if blocking_recording or self._voice.recognizing:
            self.send_btn.setEnabled(False)
            return
        has_text = bool(self.input.toPlainText().strip())
        self.send_btn.setEnabled((not self._busy) and has_text)

    def set_mode(self, mode: str) -> None:
        self._mode = "default"
        if not self._busy:
            self._set_status("就绪")

    def _load_model_choices(self) -> tuple[list[dict], str, str, str]:
        from personai.admin.store import chat_models_snapshot

        try:
            selection = chat_models_snapshot()
            return (
                list(selection.get("choices") or []),
                str(selection.get("selectedProviderId") or ""),
                str(selection.get("revision") or ""),
                "",
            )
        except Exception:  # noqa: BLE001
            return [], "", "", "读取模型失败，请重新打开"

    def _open_model_popover(self) -> None:
        from personai.desktop.pet_popovers import ModelPickerPopover

        choices, selected_id, revision, err = self._load_model_choices()
        popover = ModelPickerPopover(
            self,
            choices=choices,
            selected_id=selected_id,
            on_select=lambda pid, rev=revision: self._select_chat_model(pid, rev),
            on_open_settings=lambda: self.settings_requested.emit(),
            error_text=err,
        )
        self._active_popover = popover
        anchor = self.nameplate.mapToGlobal(QPoint(0, -6))
        popover.popup_at(anchor, anchor_above=True)

    def _open_more_popover(self) -> None:
        from personai.desktop.pet_popovers import ChatMorePopover

        choices, selected_id, revision, err = self._load_model_choices()
        popover = ChatMorePopover(
            self,
            choices=choices,
            selected_id=selected_id,
            on_select_model=lambda pid, rev=revision: self._select_chat_model(pid, rev),
            on_open_history=self._open_chat_history,
            on_clear_chat=self._clear_messages,
            can_clear=bool(self._messages) and not self._busy,
            on_open_settings=lambda: self.settings_requested.emit(),
            error_text=err,
        )
        self._active_popover = popover
        anchor = self.more_btn.mapToGlobal(QPoint(self.more_btn.width() - 222, -6))
        popover.popup_at(anchor, anchor_above=True)

    def _populate_model_menu(self) -> None:
        from personai.admin.store import chat_models_snapshot
        self.model_menu.clear()
        try:
            selection = chat_models_snapshot()
            for provider in selection['choices']:
                # Escape Qt mnemonic markers in user-supplied names.
                label = f"{provider['name'] or provider['id']} / {provider['model']}".replace('&', '&&')
                action = self.model_menu.addAction(label)
                action.setCheckable(True)
                action.setChecked(provider['id'] == selection['selectedProviderId'])
                action.triggered.connect(
                    lambda _checked=False, pid=provider['id'], rev=selection['revision']:
                    self._select_chat_model(pid, rev)
                )
            if not selection['choices']:
                self.model_menu.addAction("暂无可用聊天模型").setEnabled(False)
        except Exception:
            self.model_menu.addAction("读取模型失败，请重新打开").setEnabled(False)
        self.model_menu.addSeparator()
        settings = self.model_menu.addAction("模型设置…")
        settings.triggered.connect(lambda _checked=False: self.settings_requested.emit())

    def _select_chat_model(self, provider_id: str, revision: str) -> None:
        from personai.admin.store import select_chat_model
        if getattr(self, '_shutting_down', False):
            return
        try:
            select_chat_model(provider_id, revision)
        except ValueError:
            self._set_status("配置已变化或模型不可用，请重新选择")
        except Exception:
            self._set_status("模型切换未完成，请重试")
        else:
            self._set_status("模型已切换，下轮生效" if self._busy else "模型已切换")

    def refresh_model_status(self) -> None:
        """Called on the GUI thread after model settings have been saved."""
        if not getattr(self, "_shutting_down", False):
            self._set_status(self._status_text)

    def _assistant_display_name(self) -> str:
        try:
            from personai.prompts.assistant_identity import assistant_identity

            name = str(assistant_identity().get("name") or "").strip()
            return name or "桌宠"
        except Exception:  # noqa: BLE001
            return "桌宠"

    def _set_status(self, text: str) -> None:
        self._status_text = text
        default_model_label = self._model_status_label()
        model_label = self._active_model_label or default_model_label
        name = self._assistant_display_name()
        if hasattr(self, "name_tag"):
            self.name_tag.setText(f"● {name}")
        body = f"· {text} · {model_label}" if text else ""
        self.status_label.setText(body)
        tooltip = f"{name} · {text or '就绪'}\n当前模型：{model_label}\n点击铭牌可快速切换模型"
        self.status_label.setToolTip(tooltip)
        if hasattr(self, "nameplate"):
            self.nameplate.setToolTip(tooltip)
        if hasattr(self, 'model_btn'):
            self.model_btn.setToolTip(f"默认聊天模型：{default_model_label}\n切换后新一轮对话生效；正在生成的回复继续使用原模型")
        self.status_label.setVisible(bool(body))

    def _model_status_label(self) -> str:
        try:
            info = self._conversation.model_info()
            if info is not None:
                return compact_label(f"{info['name']} / {info['model']}", 34)
            return "未配置模型"
        except Exception:
            return "模型状态未知"

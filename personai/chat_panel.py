"""可嵌入的聊天面板（PySide6）——桌宠窗口展开后内嵌于其中。

从独立 ChatWindow 抽出的纯组件：深色气泡、流式逐字、后台线程补全。
不含窗口外壳，由 PetWindow 在展开时塞进布局。

设计语言照搬自 SimplePetViewer.css：用户=紫蓝渐变右对齐，
助手=半透明白左对齐，流式末尾闪烁光标。
"""
from __future__ import annotations

import re
import threading
import time

from PySide6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, Qt, Signal, QObject, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QGraphicsOpacityEffect,
    QLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import memory
from . import emotion as emotion_mod
from .prompt_builder import build_system_prompt
from .provider_client import load_providers, stream_chat
from .settings_store import load_provider_settings
from .config import load_app_config

from .log import get_logger

_log = get_logger("chat_panel")

USER_GRAD = "qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #667eea, stop:1 #764ba2)"
ASSISTANT_BG = "#34343f"
INPUT_BG = "#14141c"

# 拖进聊天区的文件:只认学习资料能吃的类型。目录也收(整个文件夹的教材)。
_DROP_SUFFIXES = frozenset({".pdf", ".md", ".markdown"})
_IMPORT_SUBJECT_PLACEHOLDER = "？"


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

_SENT_END = "，。！？、,.!?;；:：…"
# 续说合并的总封顶:一直断断续续说也不能无限攒下去,到点先发出去
MERGE_MAX_HOLD_SECONDS = 12.0
# 每条气泡独立停留一段时间，过期后淡出；历史数据和滚动位置仍保留。
CHAT_BUBBLE_TIMEOUT_MS = 120_000
CHAT_BUBBLE_FADE_MS = 900

# 气泡显示前剥 markdown 记号用的正则。刻意**保留换行**:分条和段落是模型的
# 表达结构,压成一行就全毁了(朗读才需要压行,见 voice.tts_text)。
# 图片必须排在链接前面,否则 ![alt](url) 会先被链接规则吃掉一个 "!"。
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.S)
_MD_STRIKE_RE = re.compile(r"~~(.+?)~~", re.S)
_MD_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)")
_MD_ITALIC_UNDER_RE = re.compile(r"(?<![A-Za-z0-9_])_(?!\s)([^_\n]+?)(?<!\s)_(?![A-Za-z0-9_])")
_MD_HEADING_RE = re.compile(r"^(\s{0,3})#{1,6}\s+", re.M)
_MD_QUOTE_RE = re.compile(r"^(\s{0,3})>\s?", re.M)
_MD_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+", re.M)
# 上发历史的默认条数上限:桌宠常驻跑几天,_messages 只增不减,全量上发会让
# token 成本与首字延迟随聊天时长线性涨。UI 气泡与本地列表不受此限。
DEFAULT_HISTORY_MAX_MESSAGES = 60


def _tail_history(messages: list[dict]) -> list[dict]:
    """取最近 N 条上发(app-config `chatHistoryMaxMessages`,0/负数 = 不限)。

    从头部丢弃时保证不以 assistant 开头(有些 provider 对
    user/assistant 交替有要求,且孤零零的回答没上文也没意义)。
    """
    try:
        limit = int(
            load_app_config().get(
                "chatHistoryMaxMessages", DEFAULT_HISTORY_MAX_MESSAGES
            )
        )
    except (TypeError, ValueError):
        limit = DEFAULT_HISTORY_MAX_MESSAGES
    if limit <= 0 or len(messages) <= limit:
        return list(messages)
    tail = messages[-limit:]
    while tail and tail[0].get("role") == "assistant":
        tail = tail[1:]
    return tail


def join_speech_fragments(prev: str, nxt: str) -> str:
    """把同一句话被切开的两段语音拼回去。

    Paraformer 一般不带标点、Whisper 带,所以两种都要照顾:前段已有结尾标点就
    直接接;两侧都是中日韩字符时补一个逗号(保留停顿感,又不臆造句末语气);
    其余情况(英文/数字混说)用空格。
    """
    a = (prev or "").strip()
    b = (nxt or "").strip()
    if not a:
        return b
    if not b:
        return a
    if a[-1] in _SENT_END:
        return a + b
    if "一" <= a[-1] <= "鿿" and "一" <= b[0] <= "鿿":
        return a + "，" + b
    return a + " " + b


class _Signals(QObject):
    delta = Signal(str)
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


class _Bubble(QLabel):
    """单条消息气泡。role: 'user' | 'assistant'。

    浮动形态下气泡直接压在桌面上,底色必须不透明、边缘要有轮廓,
    否则落在浅色壁纸上会糊成一片。
    """

    def __init__(self, text: str, role: str) -> None:
        # 先以空文本初始化:下面的 setText override 要用到 _role,
        # 而 super().__init__(text) 会在它赋值前就触发一次 setText。
        super().__init__("")
        self._role = role
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setMaximumWidth(300)  # 约占整栏 75%,和参考图的气泡比例一致
        if role == "user":
            self.setStyleSheet(
                f"background:{USER_GRAD}; color:white; padding:8px 13px;"
                "border-radius:14px; font-size:13px;"
                "border:1px solid rgba(255,255,255,40);"
            )
        else:
            self.setStyleSheet(
                f"background:{ASSISTANT_BG}; color:#f2f3f8; padding:8px 13px;"
                "border-radius:14px; font-size:13px;"
                "border:1px solid rgba(255,255,255,34);"
            )
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        """助手气泡在显示前剥掉 markdown 记号。

        QLabel 只认 HTML 不认 markdown,所以 `**粗体**` 之类本来就会原样显示;
        而 TextFormat 又必须锁死在 PlainText —— 模型偶尔会吐出 `<div>` 这类
        尖括号内容,一旦按富文本解析就会吞内容。两相叠加的结果是满屏星号和
        反引号,所以这里直接把记号去掉。

        只处理助手:用户自己打的字原样保留,剥掉等于改了他的输入。
        """
        super().setText(clean_markdown_for_display(text) if self._role == "assistant" else text)


def clean_markdown_for_display(text: str) -> str:
    """把 markdown 记号剥成干净纯文本,**保留换行**。

    和 voice.tts_text 同源但用途不同:朗读要把内容压成一行,气泡是视觉的,
    分条和段落结构必须留着,否则模型辛苦分好的条全会挤成一坨。

    代码块整体保留原样(包括其中的星号),只去掉围栏那一行;其余按行处理。
    """
    parts = re.split(r"(```.*?```)", str(text or ""), flags=re.S)
    out: list[str] = []
    for part in parts:
        if part.startswith("```"):
            inner = part[3:].rsplit("```", 1)[0]
            # 去掉 ```python 这类语言标注行,代码本身一字不动
            if "\n" in inner:
                inner = inner.split("\n", 1)[1]
            out.append(inner.rstrip("\n"))
        else:
            out.append(_clean_markdown_prose(part))
    return "".join(out)


def _clean_markdown_prose(text: str) -> str:
    t = _MD_INLINE_CODE_RE.sub(r"\1", text)
    t = _MD_IMAGE_RE.sub(r"\1", t)
    t = _MD_LINK_RE.sub(r"\1", t)
    t = _MD_BOLD_RE.sub(r"\1", t)
    t = _MD_STRIKE_RE.sub(r"\1", t)
    t = _MD_ITALIC_STAR_RE.sub(r"\1", t)
    t = _MD_ITALIC_UNDER_RE.sub(r"\1", t)
    t = _MD_HEADING_RE.sub(r"\1", t)   # ## 标题 → 标题
    t = _MD_QUOTE_RE.sub(r"\1", t)     # > 引用 → 引用
    t = _MD_BULLET_RE.sub(r"\1• ", t)  # - 条目 → • 条目
    return t


class ChatPanel(QWidget):
    """内嵌聊天面板。可被 PetWindow 在展开时加入布局。"""

    animation_requested = Signal(str)
    emotion_detected = Signal(str)  # LLM 回复开头的 [情绪] 标记 → Live2D 表情
    reply_finished = Signal(str)  # 完整回复文本(已剥情绪标记),用于 TTS 朗读
    voice_recording_started = Signal()  # 通知外层停止 TTS，避免录到桌宠自己的声音
    confirm_speech_requested = Signal(str)  # 桌宠用语音把确认问题念出来(window_pet 接 TTS)
    collapse_requested = Signal()  # 用户点「收起」:window_pet 据此收起聊天、回全身立绘

    def __init__(self, mode: str = "default") -> None:
        super().__init__()
        self._mode = "default"
        self._messages: list[dict] = []
        self._busy = False
        self._cur_bubble: _Bubble | None = None
        self._cur_text = ""
        self._last_failed_user: str | None = None
        self._error_action_widget: QWidget | None = None
        self._cancel_event: threading.Event | None = None
        self._speech_input = None
        self._speech_recording = False
        self._speech_recognizing = False
        self._speech_always_cycle = False
        self._speech_suspended = False
        # 本次会话中用户选择打字后，不允许回复/朗读/重试定时器自动开麦。
        # 与 TTS 的临时暂停分开：仅点击麦克风才解除，不改全局语音配置。
        self._text_input_active = False
        # 语音连续失败次数,用于退避重连;一旦真的收到音频就清零
        self._speech_fail_streak = 0
        # 最后一条用户消息是口述还是打字:对话习惯统计据此推断偏好
        # (语音用户听大段文字尤其痛苦,回复该更短更口语)
        self._last_input_via_voice = False
        # 唤醒后续窗口:叫过一次唤醒词/桌宠刚说完话后的一段时间内,
        # 常驻监听不再要求唤醒词,可以直接连续对话
        self._followup_until = 0.0
        # 续说合并:识别出一段后先攒住不发,窗口内用户又说了就拼成一句。
        # 端点检测再宽也只能等固定时长,超时仍会切段;这层保证切段不等于发两条。
        self._merge_pending = ""
        self._merge_started_at = 0.0
        self._merge_force_flush = False
        self._merge_checkin_only = False
        self._merge_timer = QTimer(self)
        self._merge_timer.setSingleShot(True)
        self._merge_timer.timeout.connect(self._flush_merge)
        # 桌宠正在朗读:此时监听切到「KWS 门」模式,喊唤醒词可打断它说话
        self._tts_speaking = False
        self._speech_restart_timer = QTimer(self)
        self._speech_restart_timer.setSingleShot(True)
        self._speech_restart_timer.timeout.connect(self._start_always_listening)
        # 情绪标记流式剥离:标记在最前几个 delta 里,先缓冲到能判定再上屏
        self._emotion_enabled = False
        self._emo_pending = False
        self._emo_buf = ""
        # 流式合帧:delta 只累积,45ms 定时器统一 setText+滚动(见 _append_delta)
        self._stream_dirty = False
        self._stream_paint_timer = QTimer(self)
        self._stream_paint_timer.setInterval(45)
        self._stream_paint_timer.timeout.connect(self._flush_stream_paint)
        # 气泡是临时展示层：旧气泡和超时气泡淡出，但消息本身仍留在滚动历史中。
        self._bubble_effects: dict[QWidget, QGraphicsOpacityEffect] = {}
        self._bubble_fade_timers: dict[QWidget, QTimer] = {}
        self._bubble_animations: dict[QWidget, QPropertyAnimation] = {}
        self._history_browsing = False
        # 语音确认：worker 发来的待确认工具调用。{"box":…, "evt":…, "reprompted":bool}
        self._pending_confirm: dict | None = None
        self._confirm_timer = QTimer(self)
        self._confirm_timer.setInterval(400)
        self._confirm_timer.timeout.connect(self._tick_confirm)
        self._signals = _Signals()
        self._signals.delta.connect(self._append_delta)
        self._signals.done.connect(self._on_done)
        self._signals.failed.connect(self._on_failed)
        self._signals.confirm.connect(self._on_confirm_request)
        self._build_ui()
        # 常驻听要建 QAudioSource,别和首帧抢主线程。
        self._schedule_always_listening(4000)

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

        # —— 页脚：状态行 + 胶囊输入条，横跨整宽 ——
        self.footer = QWidget()
        self.footer.setStyleSheet("background:transparent;")
        footer_layout = QVBoxLayout(self.footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(4)

        # —— 状态行（浮在桌面上，压到最小存在感）——
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(6)
        self.status_label = QLabel("")
        # 浮动形态下这行字直接压在壁纸上,必须自带底色。原先是「深色面板上的
        # 浅灰字」,面板一去掉,遇上浅色壁纸就完全看不见了。
        self.status_label.setStyleSheet(
            "QLabel{color:#dfe3ee; font-size:10.5px;"
            "background:rgba(20,20,28,200); border-radius:8px; padding:2px 8px;}"
        )
        self.status_label.setWordWrap(True)
        # 不给拉伸:让这条小黑药丸贴着文字宽度,而不是横贯整行变成一根条
        status_row.addWidget(self.status_label)
        status_row.addStretch(1)
        self.retry_btn = QPushButton("重试")
        self.retry_btn.clicked.connect(self._retry_last)
        self.retry_btn.setVisible(False)
        self.retry_btn.setStyleSheet(
            "QPushButton{background:rgba(42,47,61,215); color:#f4d06f;"
            "border:none; border-radius:9px; padding:3px 10px; font-size:11px;}"
            "QPushButton:hover{background:rgba(54,59,75,235);}"
        )
        status_row.addWidget(self.retry_btn)
        self.clear_btn = QPushButton("清空")
        self.clear_btn.clicked.connect(self._clear_messages)
        self.clear_btn.setVisible(False)
        self.clear_btn.setStyleSheet(
            "QPushButton{background:rgba(37,41,54,215); color:#aeb5c8;"
            "border:none; border-radius:9px; padding:3px 10px; font-size:11px;}"
            "QPushButton:hover{background:rgba(48,54,70,235);}"
            "QPushButton:disabled{color:#5c6270;}"
        )
        status_row.addWidget(self.clear_btn)
        # 「收起」常驻:聊天打开时总有个一眼能找到的出口,不必记得双击立绘。
        # 清空/重试只在有内容或出错时才露面,这个不同——它永远在。
        self.collapse_btn = QPushButton("收起")
        self.collapse_btn.setToolTip("隐藏聊天框，回到全身立绘（双击立绘可再打开）")
        self.collapse_btn.clicked.connect(self.collapse_requested.emit)
        self.collapse_btn.setStyleSheet(
            "QPushButton{background:rgba(37,41,54,215); color:#aeb5c8;"
            "border:none; border-radius:9px; padding:3px 10px; font-size:11px;}"
            "QPushButton:hover{background:rgba(48,54,70,235); color:#f2f3f8;}"
        )
        status_row.addWidget(self.collapse_btn)
        footer_layout.addLayout(status_row)

        # —— 输入栏：一根胶囊条，输入框和按钮都装在里面 ——
        # 关键是「看上去只有一根条」:外层容器画圆角底,里面的控件一律透明无框,
        # 否则又会变成「方框输入框 + 两个方块按钮」那种三件套。
        self.input_bar = QWidget()
        self.input_bar.setObjectName("inputBar")
        self.input_bar.setStyleSheet(
            "QWidget#inputBar{background:rgba(20,20,28,225);"
            "border:1px solid rgba(255,255,255,28); border-radius:18px;}"
        )
        bar = QHBoxLayout(self.input_bar)
        bar.setContentsMargins(14, 4, 6, 4)
        bar.setSpacing(2)
        self.input = _Composer()
        self.input.send_requested.connect(self._send)
        self.input.escape_pressed.connect(self.collapse_requested.emit)
        self.input.files_dropped.connect(self.handle_dropped_files)
        self.input.textChanged.connect(self._sync_send_enabled)
        self.input.setStyleSheet(
            "QPlainTextEdit{background:transparent; color:#f4f4f8;"
            "border:none; padding:0; font-size:12.5px;}"
            "QScrollBar:vertical{background:transparent;width:0;}"
        )
        bar.addWidget(self.input, 1)
        self.mic_btn = QPushButton("🎙")
        self.mic_btn.setFixedSize(30, 30)
        self.mic_btn.setToolTip("点击开始说话；停顿约 1 秒自动识别，再点可提前结束")
        # 不接键盘焦点:QPushButton 默认 StrongFocus,焦点落到它上面再按空格
        # 就会开麦。开麦必须是鼠标点按钮这一个动作,别的按键都不该碰到它。
        self.mic_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mic_btn.clicked.connect(self._toggle_speech_input)
        self.mic_btn.setStyleSheet(
            "QPushButton{background:transparent;color:#8fd3ff;border:none;"
            "border-radius:15px;font-size:14px;}"
            "QPushButton:hover{background:rgba(143,211,255,38);}"
            "QPushButton:disabled{color:#566777;}"
        )
        bar.addWidget(self.mic_btn)
        self.send_btn = QPushButton("↑")
        self.send_btn.setFixedSize(30, 30)
        self.send_btn.setToolTip("发送（Enter）")
        self.send_btn.clicked.connect(self._send)
        self.send_btn.setStyleSheet(
            "QPushButton{background:rgba(140,180,255,42); color:#cfe0ff;"
            "border:none; border-radius:15px; font-size:15px; font-weight:700;}"
            "QPushButton:hover{background:rgba(140,180,255,80);}"
            "QPushButton:disabled{background:transparent; color:#5a6f99;}"
        )
        bar.addWidget(self.send_btn)
        footer_layout.addWidget(self.input_bar)
        layout.addWidget(self.footer)
        self._set_status("就绪")
        self._sync_send_enabled()

    # —— 对话循环 ——

    def focus_input(self) -> None:
        self.input.setFocus()

    def submit_text(self, text: str) -> bool:
        """供麦克风等外部输入直接发送。忙碌/空文本时返回 False。"""
        value = (text or "").strip()
        # 有待语音确认的工具调用时，这句话是「可以/不行」的回答，不是新消息
        if value and self._try_resolve_confirm(value):
            return True
        blocking_recording = self._speech_recording and not self._speech_always_cycle
        if self._busy or blocking_recording or self._speech_recognizing or not value:
            return False
        # 这条入口只有语音/合并后的口述会走到,记来源供对话习惯统计
        self._last_input_via_voice = True
        self._send_text(value, render_user=True)
        return True

    # —— 语音确认（工具调用需要用户点头时，桌宠口头问、用户口头/打字答）——

    def _on_confirm_request(self, interaction: object, box: dict, evt: threading.Event) -> None:
        """UI 线程：收到 worker 的确认请求 → 念出问题并开始听回答。"""
        if getattr(self, "_shutting_down", False):
            box["expired"] = True
            evt.set()
            return
        from .tools.voice_confirm import build_confirm_question

        question = build_confirm_question(
            interaction if isinstance(interaction, dict) else {}
        )
        self._pending_confirm = {"box": box, "evt": evt, "reprompted": False}
        self._add_bubble(question, "assistant")
        # 回复占位气泡「▍」在发消息时就建好了,排在问题上面;工具跑完最终回复
        # 会填进那个占位——用户看到的顺序就成了「结果 → 可以吗? → 可以」,
        # 像是问完才答。占位还空着就把它挪到问题后面,顺序才对得上时间线。
        if self._cur_bubble is not None and not self._cur_text:
            self._move_bubble_to_end(self._cur_bubble)
        self._scroll_to_bottom()
        _log.info(
            "工具确认: 上一句来自%s, 打字模式=%s",
            "语音" if self._last_input_via_voice else "打字",
            self._text_input_active,
        )
        if self._last_input_via_voice:
            self._set_status("等待你回答：可以 / 不行（说出来或打字都行）")
        else:
            self._set_status("等待你回答：在输入框打 可以 / 不行 后回车")
        self._sync_input_enabled()
        # 发消息时输入框被禁用过,Qt 会把焦点挪到旁边的按钮上;
        # 不拉回来的话用户敲的「可以」不进输入框,回车还会按到停止键
        self.input.setFocus()
        self.confirm_speech_requested.emit(question)
        self._confirm_timer.start()

    def _confirm_listens_by_voice(self) -> bool:
        """确认回答要不要开麦听:只有这句请求本身是口述的才听。

        原先只看「打字模式」标记,它在某些路径下会被清掉,结果打字发的
        导入请求也会莫名开麦。改成看请求的来源:打字发的就等打字回答。
        """
        if self._text_input_active or not self._last_input_via_voice:
            return False
        return bool(load_app_config().get("speechInputEnabled", True))

    def _tick_confirm(self) -> None:
        """轮询：TTS 念完且没在录音时，开一段直录来听回答；worker 超时则收尾。

        不依赖「TTS 结束」信号：TTS 失败/被关时它不会来，轮询两种情况都覆盖。
        """
        pending = self._pending_confirm
        if pending is None:
            self._confirm_timer.stop()
            return
        if pending["box"].get("expired"):
            # worker 已按超时拒绝并继续了，这边只收尾
            self._clear_pending_confirm()
            self._set_status("确认超时，已按拒绝处理")
            return
        if (
            self._speech_suspended  # 桌宠还在念问题（无 barge-in 的暂停路径）
            or self._tts_speaking  # barge-in 路径:同样等它念完再听
            or self._speech_recognizing
        ):
            return
        if not self._confirm_listens_by_voice():
            return  # 打字发的请求 / 语音输入关着：等打字回答或超时
        speech = self._ensure_speech_input()
        if speech is None:
            return
        if speech.is_recording:
            # 空转在纯唤醒门后听不到「可以」——换成免门直录;
            # 已在录用户说话时别打断
            if not getattr(speech, "ungated_vad_open", False) and not getattr(
                speech, "is_capturing", False
            ):
                self._speech_always_cycle = False
                speech.cancel()
                _log.info("工具确认开麦(替换常驻监听)")
                speech.start_recording()
            return
        _log.info("工具确认开麦(听「可以/不行」)")
        speech.start_recording()

    def _try_resolve_confirm(self, text: str) -> bool:
        """把一句回答交给待确认项。返回 True 表示这句话已被确认流程消费。"""
        pending = self._pending_confirm
        if pending is None:
            return False
        from .tools.voice_confirm import approval_from_reply

        if pending["box"].get("expired"):
            self._clear_pending_confirm()
            self._set_status("刚才的确认已超时，这句话没有生效")
            return True
        approval = approval_from_reply(text)
        if approval is None:
            # 听不清/反问：安全默认不放行；只补问一次，之后继续听直到超时
            if not pending["reprompted"]:
                pending["reprompted"] = True
                self.confirm_speech_requested.emit("没听清，回答可以，或者不行，就好。")
            self._set_status("没听清…请回答 可以 / 不行")
            return True
        pending["box"]["approval"] = approval
        pending["evt"].set()
        self._clear_pending_confirm()
        self._add_bubble(text, "user")
        self._scroll_to_bottom()
        approved = approval.get("decision") == "approve"
        self._set_status("好，这就去开" if approved else "好，不动它")
        return True

    def _clear_pending_confirm(self) -> None:
        self._pending_confirm = None
        self._confirm_timer.stop()
        if self._speech_input is not None and (
            self._speech_input.is_recording or self._speech_input.is_recognizing
        ):
            self._speech_input.cancel()
        self._sync_input_enabled()

    def _ensure_speech_input(self):
        if getattr(self, "_shutting_down", False):
            return None
        if self._speech_input is not None:
            return self._speech_input
        try:
            from .speech_input import SpeechInput

            speech = SpeechInput(self)
            speech.recording_changed.connect(self._on_speech_recording_changed)
            speech.recognizing_changed.connect(self._on_speech_recognizing_changed)
            speech.voice_detected.connect(self.voice_recording_started.emit)
            speech.transcribed.connect(self._on_speech_transcribed)
            speech.failed.connect(self._on_speech_failed)
            self._speech_input = speech
            return speech
        except Exception as e:  # noqa: BLE001
            self._on_speech_failed(f"语音输入不可用：{e}")
            return None

    def shutdown(self) -> None:
        """Stop microphone and deferred callbacks before application exit."""
        if getattr(self, "_shutting_down", False):
            return
        self._shutting_down = True
        self._speech_suspended = True
        self._speech_always_cycle = False
        for name in ("_speech_restart_timer", "_merge_timer", "_stream_paint_timer", "_confirm_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                timer.stop()
        self._merge_pending = ""
        self._followup_until = 0.0
        if self._pending_confirm is not None:
            self._pending_confirm["box"]["expired"] = True
            self._pending_confirm["evt"].set()
            self._pending_confirm = None
        if self._cancel_event is not None:
            self._cancel_event.set()
        if self._speech_input is not None:
            self._speech_input.cancel()

    def _always_listening_enabled(self) -> bool:
        if getattr(self, "_shutting_down", False) or getattr(self, "_text_input_active", False):
            return False
        cfg = load_app_config()
        return bool(
            cfg.get("speechInputEnabled", True)
            and cfg.get("speechAlwaysListeningEnabled", False)
        )

    def _schedule_always_listening(self, delay_ms: int = 450) -> None:
        if getattr(self, "_shutting_down", False):
            return
        if not self._always_listening_enabled() or self._speech_suspended:
            return
        self._speech_restart_timer.start(max(0, int(delay_ms)))

    def _start_always_listening(self) -> None:
        if getattr(self, "_shutting_down", False):
            return
        if (
            not self._always_listening_enabled()
            or self._speech_suspended
            or self._busy
            or self._speech_recording
            or self._speech_recognizing
        ):
            return
        speech = self._ensure_speech_input()
        if speech is None:
            return
        self._speech_always_cycle = True
        # 续聊/续说仍架 KWS(电视/旁人不能只靠能量进 ASR),同时打开近讲能量门:
        # 用户接话不用再喊名字,但远场环境音过不了更高的起说门。
        # 桌宠朗读时绝不开近讲门,否则扬声器会自我打断。
        skip_gate = (self._in_followup() or bool(self._merge_pending)) and not self._tts_speaking
        if not speech.start_recording(wait_forever=True, skip_wake_gate=skip_gate):
            self._speech_always_cycle = False
            self._schedule_always_listening(1500)

    def on_tts_state(self, speaking: bool) -> None:
        """桌宠开口/闭嘴时由 window_pet 调用。

        说话期间不再一刀切静音麦克风:KWS 模型可用时保持带门监听,
        用户喊「小喵」就能打断朗读直接说下一句(voice_detected →
        voice_recording_started → window_pet 停 TTS,命令继续录完转写)。
        KWS 不可用时退回旧的暂停策略——没有声学门,扬声器里桌宠自己的
        声音会触发人声检测,把自己打断。
        """
        if getattr(self, "_shutting_down", False):
            return
        if speaking:
            if self._barge_in_available():
                self._tts_speaking = True
                self._restart_listening_for_barge_in()
            else:
                self.set_speech_suspended(True)
            return
        self._tts_speaking = False
        if self._speech_suspended:
            self.set_speech_suspended(False)
            return
        # barge-in 路径正常收尾:开免唤醒窗口;若监听还空转在纯唤醒门后,
        # 重启成「带门 + 近讲能量门」让用户可以直接接话。正在录用户命令时绝不动它。
        self._arm_reply_followup()
        speech = self._speech_input
        if (
            speech is not None
            and speech.is_recording
            and not getattr(speech, "ungated_vad_open", False)
            and not getattr(speech, "is_capturing", False)
            and self._in_followup()
        ):
            self._speech_always_cycle = False
            speech.cancel()
        self._schedule_always_listening(250)

    def _barge_in_available(self) -> bool:
        """朗读期间继续监听是否安全:必须有 KWS 声学门,否则会自我打断。"""
        if getattr(self, "_text_input_active", False):
            return False
        cfg = load_app_config()
        if not bool(cfg.get("speechBargeInEnabled", True)):
            return False
        if not (
            cfg.get("speechInputEnabled", True)
            and cfg.get("speechAlwaysListeningEnabled", False)
        ):
            return False
        if not bool(cfg.get("speechWakeWordRequired", True)):
            return False
        try:
            from .speech_input import resolve_kws_model_dir

            return resolve_kws_model_dir() is not None
        except Exception:  # noqa: BLE001
            return False

    def _restart_listening_for_barge_in(self) -> None:
        """朗读开始:确保监听在跑、带 KWS 门且近讲能量门已关。

        近讲门还开着时扬声器里桌宠自己的声音会被当成用户说话,必须重启成纯唤醒门。
        """
        if getattr(self, "_text_input_active", False):
            return
        speech = self._ensure_speech_input()
        if speech is None or speech.is_recognizing:
            return
        if speech.is_recording:
            if getattr(speech, "kws_armed", False) and not getattr(
                speech, "ungated_vad_open", False
            ):
                return  # 已经是纯唤醒门监听,正合适
            self._speech_always_cycle = False
            speech.cancel()
        self._speech_restart_timer.stop()
        self._speech_always_cycle = True
        if not speech.start_recording(wait_forever=True, skip_wake_gate=False):
            self._speech_always_cycle = False

    def set_speech_suspended(self, suspended: bool) -> None:
        """桌宠朗读期间暂停常驻监听，结束后自动恢复。"""
        self._speech_suspended = bool(suspended)
        if suspended:
            self._speech_restart_timer.stop()
            self._speech_always_cycle = False
            if self._speech_input is not None:
                self._speech_input.cancel()
        else:
            # 桌宠刚说完话 → 用户很可能要接话,开一段免唤醒窗口
            self._arm_reply_followup()
            self._schedule_always_listening(300)

    # —— 唤醒后续窗口 ——

    def _followup_seconds(self) -> float:
        """免唤醒窗口时长(秒)。0 = 关闭,回到每句都要唤醒词。"""
        try:
            return max(0.0, float(load_app_config().get("speechFollowupSeconds", 8)))
        except (TypeError, ValueError):
            return 8.0

    def _arm_followup(self) -> None:
        seconds = self._followup_seconds()
        if seconds > 0:
            self._followup_until = time.monotonic() + seconds

    def _arm_reply_followup(self) -> None:
        """回复/朗读结束不等于语音唤醒；仅口述对话允许免唤醒续聊。"""
        if self._last_input_via_voice:
            self._arm_followup()
        else:
            self._followup_until = 0.0

    def _in_followup(self) -> bool:
        return time.monotonic() < self._followup_until

    # —— 续说合并 ——

    def _merge_window_seconds(self) -> float:
        """识别完成后再等多久确认用户说完。0 = 关闭,识别完立刻发。"""
        try:
            value = float(load_app_config().get("speechMergeWindowSeconds", 0.9))
        except (TypeError, ValueError):
            return 0.9
        return max(0.0, min(value, 5.0))

    def _flush_merge(self) -> None:
        """把攒住的语音片段作为一条消息发出去。"""
        if getattr(self, "_shutting_down", False):
            return
        speech = self._speech_input
        if speech is not None and (
            speech.is_recognizing or getattr(speech, "is_capturing", False)
        ):
            # 用户的续说正在录音/转写,等它落地拼上再发,否则上半句先跑了
            self._merge_timer.start(200)
            return
        self._merge_timer.stop()
        text = self._merge_pending.strip()
        self._merge_pending = ""
        self._merge_started_at = 0.0
        self._merge_force_flush = False
        self._merge_checkin_only = False
        if not text:
            return
        self._set_status(f"听到：{self._compact_label(text, 28)}")
        if not self.submit_text(text):
            self.input.setPlainText(text)
            self._schedule_always_listening()

    def _cancel_merge(self) -> None:
        """丢弃攒住的片段(用户改用打字/清空对话等)。"""
        self._merge_timer.stop()
        self._merge_pending = ""
        self._merge_started_at = 0.0
        self._merge_force_flush = False
        self._merge_checkin_only = False

    def _toggle_speech_input(self) -> None:
        if self._busy or self._speech_recognizing:
            return
        if not load_app_config().get("speechInputEnabled", True):
            self._set_status("语音输入已在设置中关闭")
            return
        speech = self._ensure_speech_input()
        if speech is None:
            return
        self._text_input_active = False
        self.mic_btn.setToolTip("点击开始说话；停顿约 1 秒自动识别，再点可提前结束")
        if speech.is_recording:
            # 用户主动点按钮时按普通听写处理，不要求唤醒词。
            # 手动收尾是「我说完了」的明确信号,识别出来直接发,不进合并窗口。
            self._speech_always_cycle = False
            self._merge_force_flush = True
            speech.stop_and_transcribe()
            return
        self._speech_always_cycle = False
        self.voice_recording_started.emit()
        _log.info("手动开麦(麦克风按钮)")
        speech.start_recording()

    def _on_speech_recording_changed(self, recording: bool) -> None:
        self._speech_recording = recording
        self.mic_btn.setText("■" if recording else "🎙")
        if recording:
            style = (
                "QPushButton{background:#8b2d3b;color:white;border:none;"
                "border-radius:10px;padding:6px;font-size:14px;}"
                "QPushButton:hover{background:#a63b4b;}"
            )
        else:
            style = (
                "QPushButton{background:#253141;color:#8fd3ff;border:none;"
                "border-radius:10px;padding:6px;font-size:15px;}"
                "QPushButton:hover{background:#31445a;}"
                "QPushButton:disabled{color:#566777;}"
            )
        self.mic_btn.setStyleSheet(style)
        self._set_status("正在听…说完停顿会自动发送" if recording else "录音结束")
        self._sync_input_enabled()

    def _on_speech_recognizing_changed(self, recognizing: bool) -> None:
        self._speech_recognizing = recognizing
        if recognizing:
            self._set_status("正在识别语音…")
        self._sync_input_enabled()

    def _on_speech_transcribed(self, text: str) -> None:
        if getattr(self, "_shutting_down", False) or getattr(self, "_text_input_active", False):
            return
        was_always = self._speech_always_cycle
        self._speech_always_cycle = False
        # 真的把一句话录完并转写出来了 = 链路确实通,解除退避,
        # 否则一次偶发失败会让语音越退越久再也回不来
        self._speech_fail_streak = 0
        _log.info("语音识别完成（%d 字，常驻=%s）", len(text), was_always)
        if was_always:
            from .speech_input import extract_wake_command

            cfg = load_app_config()
            words = cfg.get("speechWakeWords") or ["小喵", "悠小喵"]
            if isinstance(words, str):
                words = [x.strip() for x in words.replace("，", ",").split(",")]
            # KWS 声学唤醒已确认、或还在免唤醒窗口内时,不再做文本门槛:
            # 用户叫过一次之后的连续对话不需要每句都带「小喵」
            wake_confirmed = bool(
                self._speech_input is not None
                and getattr(self._speech_input, "last_cycle_wake_confirmed", False)
            )
            command = extract_wake_command(
                text,
                [str(x) for x in words],
                required=bool(cfg.get("speechWakeWordRequired", True))
                and not wake_confirmed
                and not self._in_followup()
                # 正攒着上半句 → 这一段是同一句话的续说,不该再要唤醒词
                and not self._merge_pending,
            )
            if command is None:
                _log.info("常驻语音未命中唤醒词，忽略")
                self._set_status("常驻监听中 · 说“小喵”唤醒")
                self._schedule_always_listening(250)
                return
            # 命中一句有效对话 → 窗口续期,后面还可以继续直接说
            self._arm_followup()
            text = command

        # 只说了唤醒词的合成招呼:后面真说了内容就替换掉它,别拼成「你在吗？，…」
        was_checkin = bool(
            self._speech_input is not None
            and getattr(self._speech_input, "last_cycle_checkin", False)
        )
        window = self._merge_window_seconds()
        force = self._merge_force_flush
        self._merge_force_flush = False
        # 手动听写(非常驻循环)结束后麦克风已停,攒着只会白等;
        # 待确认的「可以/不行」也要立刻生效,不能攒
        if window <= 0 or force or not was_always or self._pending_confirm is not None:
            self._merge_pending = (
                text
                if was_checkin or not self._merge_pending
                else join_speech_fragments(self._merge_pending, text)
            )
            self._flush_merge()
            return

        if not self._merge_pending or self._merge_checkin_only:
            self._merge_pending = text
        elif was_checkin:
            pass  # 攒着真内容时又来个合成招呼 → 忽略
        else:
            self._merge_pending = join_speech_fragments(self._merge_pending, text)
        self._merge_checkin_only = was_checkin
        if not self._merge_started_at:
            self._merge_started_at = time.monotonic()
        self._set_status(f"听到：{self._compact_label(self._merge_pending, 24)}…还在听")
        # 合并窗口最长封顶,避免用户一直断续说导致永远不发
        if time.monotonic() - self._merge_started_at >= MERGE_MAX_HOLD_SECONDS:
            self._flush_merge()
            return
        self._merge_timer.start(int(window * 1000))
        # 立刻把麦克风拉起来,否则用户接的话会掉在重启监听的空档里
        self._schedule_always_listening(120)

    def _on_speech_failed(self, error: str) -> None:
        if getattr(self, "_shutting_down", False):
            return
        was_always = self._speech_always_cycle
        self._speech_always_cycle = False
        self._speech_recording = False
        self._speech_recognizing = False
        self.mic_btn.setText("🎙")
        self._set_status(error)
        self._sync_input_enabled()
        if not was_always:
            return
        # 退避重连:连续失败时越���越久。曾经因为一个误报的掉线判定,
        # 出现「每秒重建一次麦克风 + KWS」的风暴(实测 107 次),把 GUI 线程
        # 打满,33ms 渲染定时器直接饿死——表现是"立绘不动了"。
        # 判定逻辑本身已修,但任何成因的风暴都不该再拖垮界面。
        self._speech_fail_streak += 1
        delay = min(800 * (2 ** (self._speech_fail_streak - 1)), 30_000)
        if self._speech_fail_streak > 1:
            _log.warning(
                "语音连续失败 %d 次,退避 %.1f 秒后重试:%s",
                self._speech_fail_streak,
                delay / 1000,
                error,
            )
        self._schedule_always_listening(delay)

    def _add_bubble(self, text: str, role: str) -> _Bubble:
        # 浮动形态不放「你 / AI」标签:气泡靠左右对齐和配色区分就够了,
        # 多一行小字会让浮在桌面上的气泡显得杂乱。
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        bubble = _Bubble(text, role)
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
        timer.start()
        self._bubble_fade_timers[bubble] = timer

    def _fade_bubble(self, bubble: QWidget, duration: int = CHAT_BUBBLE_FADE_MS) -> None:
        effect = self._bubble_effects.get(bubble)
        if effect is None:
            return
        if self._history_browsing:
            return
        if effect.opacity() <= 0.01 and duration != CHAT_BUBBLE_TIMEOUT_MS:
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
            self._history_browsing = True
            self._restore_bubbles()
        else:
            self._history_browsing = False
            self._fade_excess_bubbles()

    def _begin_history_browsing(self) -> None:
        self._history_browsing = True
        self._restore_bubbles()

    def _end_history_browsing(self) -> None:
        bar = self.scroll.verticalScrollBar()
        self._history_browsing = bar.value() < bar.maximum()
        if not self._history_browsing:
            self._fade_excess_bubbles()

    def eventFilter(self, watched, event) -> bool:
        if watched in {self.scroll, self.scroll.viewport(), self.msg_container}:
            if event.type() == QEvent.Type.Wheel:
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
            effect.setOpacity(1.0)
            bubble.setVisible(True)

    def _scroll_to_bottom(self) -> None:
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))

    def _scroll_range_changed(self, minimum: int, maximum: int) -> None:
        self.scroll.verticalScrollBar().setValue(maximum)

    def _clear_messages(self) -> None:
        if self._busy:
            return
        self._cancel_merge()
        self._history_browsing = False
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
        self._set_status("就绪")

    def _select_text_input(self) -> None:
        """明确选择文字输入；停止当前语音及排队的自动监听。"""
        self._text_input_active = True
        self._last_input_via_voice = False
        self._followup_until = 0.0
        self._speech_restart_timer.stop()
        self._cancel_merge()
        self._speech_always_cycle = False
        if self._speech_input is not None:
            self._speech_input.cancel()
        self.mic_btn.setToolTip("当前使用文字输入；点击麦克风重新开启语音输入")

    def handle_dropped_files(self, paths: list) -> None:
        """拖入 PDF/MD:预填「导入学习库，科目是 ？」,选中问号等用户敲科目名。

        面板自己、输入框、以及被 PetWindow 重挂到别处的消息区都会把拖拽
        转到这里。正在等工具确认时不抢输入框(那一句得留给「可以/不行」)。
        """
        picked = [str(p) for p in paths if str(p).strip()]
        if not picked or self._pending_confirm is not None:
            return
        text, start, length = build_import_prompt(picked)
        self._select_text_input()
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
        if text and (not self._busy or self._pending_confirm is not None):
            self._select_text_input()
        # 待确认时优先当回答处理（此时按钮/Enter 不该触发「停止」）
        if text and self._try_resolve_confirm(text):
            self.input.clear()
            return
        if self._busy:
            self._stop_current()
            return
        if not text:
            return
        self._last_input_via_voice = False
        self._followup_until = 0.0
        self._send_text(text, render_user=True)

    def _send_text(self, text: str, *, render_user: bool) -> None:
        # 已经在发了,攒住的语音片段作废(_flush_merge 走到这里时缓冲已清空)
        self._cancel_merge()
        # 用户手动输入时停掉后台监听，避免思考期间仍占用麦克风。
        if self._speech_input is not None and self._speech_input.is_recording:
            self._speech_always_cycle = False
            self._speech_input.cancel()
        self.input.clear()
        self._remove_error_action()
        self.retry_btn.setVisible(False)
        self._last_failed_user = None
        self._cancel_event = threading.Event()
        self._messages.append({"role": "user", "content": text})
        if render_user:
            self._add_bubble(text, "user")

        self._cur_text = ""
        self._emo_pending = self._emotion_enabled
        self._emo_buf = ""
        self._cur_bubble = self._add_bubble("▍", "assistant")
        self._set_busy(True)
        self._set_status("正在思考…")
        self.animation_requested.emit("thinking")
        threading.Thread(target=self._run_stream, args=(self._cancel_event,), daemon=True).start()

    def _retry_last(self) -> None:
        if self._busy or not self._last_failed_user:
            return
        self._send_text(self._last_failed_user, render_user=False)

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
        try:
            # 每轮按最新用户消息重算 system 提示词：
            # 角色人设 + 命中的 pack 上下文。system 不进 self._messages，
            # 这样下一轮命中别的 pack 时不会残留上一轮的领域上下文。
            last_user = next(
                (m["content"] for m in reversed(self._messages) if m["role"] == "user"),
                "",
            )
            system = build_system_prompt(self._mode, last_user)
            if self._emotion_enabled:
                system = system + "\n\n" + emotion_mod.emotion_instruction()
            # 工具引导统一由 run_tool_loop_with_fallback 注入,这里只判断开关
            try:
                from .tools.policy import load_tools_config

                tools_on = load_tools_config().enabled
            except Exception:  # noqa: BLE001
                tools_on = False
            api_messages = [
                {"role": "system", "content": system},
                *_tail_history(self._messages),
            ]

            full = ""
            if tools_on:
                # 不再包 try/except:环内失败 helper 已含单次纯流式兜底;
                # helper 之外的异常(配置缺失等)直接走 failed 错误气泡——
                # 原先「except → 外层再兜一次」在 provider 全挂时会双倍请求。
                from .provider_client import complete_chat_result, resolve_model_config
                from .tools.loop import run_tool_loop_with_fallback
                from .tools.policy import load_tools_config
                from .tools.registry import get_default_registry

                cfg = resolve_model_config(self._mode)
                tools_cfg = load_tools_config()

                # 消息分诊:本地小模型先判这句话要不要联网/看屏幕/翻工作区。
                # 确信不需要的工具组本轮不发 schema;确信需要的在 system 末尾加一句
                # 「本轮判断」让主模型直接去做。决策层关着/没装/出错都返回 None,
                # 此时工具表与提示词和不分诊完全一致。跑在 worker 线程,不卡 UI。
                from . import triage

                registry = get_default_registry()
                triage_result = triage.triage_message(
                    last_user,
                    history=self._messages,
                )
                registry = triage.narrow_registry(registry, triage_result)
                hint_text = triage_result.hint_text() if triage_result else ""
                if hint_text:
                    api_messages[0] = {
                        **api_messages[0],
                        "content": str(api_messages[0].get("content") or "") + "\n\n" + hint_text,
                    }

                def complete_fn(messages, **kwargs):
                    return complete_chat_result(
                        messages,
                        mode=self._mode,
                        config=cfg,
                        tools=kwargs.get("tools"),
                        tool_choice=kwargs.get("tool_choice"),
                        should_stop=cancel_event.is_set,
                        # 默认 30s 对推理模型太短:它要先想清楚该不该调工具再回,
                        # 超时会退化成无工具请求,模型转而在正文里编造工具调用
                        timeout=tools_cfg.tool_timeout_seconds,
                    )

                def stream_fn(messages, **kwargs):
                    return stream_chat(
                        messages,
                        mode=self._mode,
                        config=cfg,
                        on_delta=kwargs.get("on_delta"),
                        should_stop=kwargs.get("should_stop") or cancel_event.is_set,
                    )

                def request_approval(interaction):
                    """worker 线程：把确认请求交给 UI 线程（桌宠语音问），阻塞等回答。

                    set_capability 有免打扰快速通道（降权/已开启/已授权过），
                    其余情况超时（默认 25s）或用户点停止 → 拒绝/取消。
                    expired 标记让 UI 侧知道不用再等。
                    """
                    from .tools.policy import load_selfconfig_config
                    from .tools.self_config import (
                        precheck_capability_confirmation,
                        remember_approval_if_capability,
                    )
                    from .tools.voice_confirm import rejected

                    payload = interaction if isinstance(interaction, dict) else {}
                    fast = precheck_capability_confirmation(payload)
                    if fast is not None:
                        return fast

                    try:
                        timeout_s = load_selfconfig_config().confirm_timeout_seconds
                    except Exception:  # noqa: BLE001
                        timeout_s = 25.0
                    # 25s 是按「口头答一句」定的;打字回答要切窗口、看清问题、敲字,
                    # 给到至少 60s,否则用户还没打完就被判拒绝,模型接着就开始编
                    if not self._last_input_via_voice:
                        timeout_s = max(timeout_s, 60.0)
                    box: dict = {}
                    evt = threading.Event()
                    self._signals.confirm.emit(interaction, box, evt)
                    deadline = time.monotonic() + timeout_s
                    while not evt.wait(0.1):
                        if cancel_event.is_set():
                            box["expired"] = True
                            return {"decision": "cancel", "content": "用户停止了本轮回复"}
                        if time.monotonic() >= deadline:
                            box["expired"] = True
                            return rejected(
                                f"等了 {int(timeout_s)} 秒没有得到明确回答，操作没有执行。"
                                "不要再次调用这个工具，也不要说已经完成；"
                                "直接告诉用户你在等确认但没等到，需要的话让用户再说一次。"
                            )
                    approval = box.get("approval")
                    if not isinstance(approval, dict):
                        return rejected("语音确认失败")
                    if approval.get("decision") == "approve":
                        # 用户要求同一能力只问一次:同意后记住,之后不再打扰
                        remember_approval_if_capability(payload)
                    return approval

                full = run_tool_loop_with_fallback(
                    api_messages,
                    registry=registry,
                    complete_fn=complete_fn,
                    stream_fn=stream_fn,
                    plain_stream=lambda msgs: stream_chat(
                        msgs,
                        mode=self._mode,
                        config=cfg,
                        on_delta=None,
                        should_stop=cancel_event.is_set,
                    ),
                    max_rounds=tools_cfg.max_rounds,
                    on_delta=self._signals.delta.emit,
                    request_approval=request_approval,
                    should_stop=cancel_event.is_set,
                    log_tag="chat_panel",
                )
            elif not cancel_event.is_set():
                full = stream_chat(
                    api_messages,
                    mode=self._mode,
                    on_delta=self._signals.delta.emit,
                    should_stop=cancel_event.is_set,
                )
            self._signals.done.emit(full, cancel_event.is_set())
        except Exception as e:  # noqa: BLE001
            self._signals.failed.emit(str(e))

    # —— UI 更新（UI 线程）——

    def _append_delta(self, delta: str) -> None:
        if getattr(self, "_shutting_down", False):
            return
        # 情绪标记在最前几个 delta 里:缓冲到出现闭括号/换行或攒够 24 字再判定,
        # 判定前气泡只显示光标,避免 "[开" 这种半截标记闪现。
        if self._emo_pending:
            self._emo_buf += delta
            head = self._emo_buf.lstrip()
            # 不以 [ 开头就不可能是情绪标记,立即放行,不让首字延迟
            not_a_tag = bool(head) and head[0] not in "[【"
            done_buffering = (
                not_a_tag
                or "]" in self._emo_buf
                or "】" in self._emo_buf
                or "\n" in self._emo_buf
                or len(self._emo_buf) > 24
            )
            if not done_buffering:
                return
            emotion, cleaned = emotion_mod.parse_leading_emotion(self._emo_buf)
            self._emo_pending = False
            self._emo_buf = ""
            if emotion:
                _log.info(f"情绪标记: {emotion}")
                self.emotion_detected.emit(emotion)
            else:
                _log.info("回复未带情绪标记(模型未遵循格式或已剥未知词)")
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

    def _on_done(self, full: str, canceled: bool = False) -> None:
        if getattr(self, "_shutting_down", False):
            return
        self._stream_paint_timer.stop()
        self._stream_dirty = False
        self._clear_pending_confirm()  # worker 已结束，残留的待确认一律作废
        text = full or self._cur_text
        # 短回复可能整条都停在缓冲里;完成时统一兜底剥一次标记
        if text:
            emotion, cleaned = emotion_mod.parse_leading_emotion(text)
            if emotion and self._emo_pending:
                self.emotion_detected.emit(emotion)
            text = cleaned
        self._emo_pending = False
        self._emo_buf = ""
        if self._cur_bubble:
            self._cur_bubble.setText(text if text else "已停止")
        if text:
            self._messages.append({"role": "assistant", "content": text})
        self._cur_bubble = None
        self._cancel_event = None
        self._set_busy(False)
        self._scroll_to_bottom()
        if canceled:
            self._set_status("已停止")
        else:
            self._arm_reply_followup()
            hint = " · 可直接接着说" if self._in_followup() else ""
            self._set_status("已回复" + hint)
        # 兜底恢复常驻监听:TTS 开着时 on_tts_state 会接管门控,
        # TTS 关着时没有别人会把监听拉起来
        self._schedule_always_listening(600)
        self.animation_requested.emit("serious" if canceled else "cheerful")
        if text and not canceled:
            self.reply_finished.emit(text)
            self._extract_memory_async(text)

    def _extract_memory_async(self, assistant_response: str) -> None:
        """对话完成后，后台抽取长期记忆与对话习惯。失败静默，绝不影响对话。"""
        last_user = next(
            (m["content"] for m in reversed(self._messages) if m["role"] == "user"),
            "",
        )
        if not last_user:
            return
        via_voice = bool(self._last_input_via_voice)

        def work() -> None:
            # 规则层先行:消息里的网址机械入库,不依赖 LLM,provider 挂了也照记
            try:
                memory.capture_urls_from_message(last_user)
            except Exception as e:  # noqa: BLE001
                _log.warning(f"网址捕获失败: {e}")
            try:
                memory.extract_from_conversation(last_user, assistant_response, self._mode)
            except Exception as e:  # noqa: BLE001
                _log.warning(f"记忆抽取线程异常: {e}")
            # 对话习惯(procedural):怎么跟用户说话,与上面的事实记忆分开存
            try:
                from . import conversation_habits

                conversation_habits.observe_turn(
                    last_user, assistant_response, via_voice=via_voice
                )
            except Exception as e:  # noqa: BLE001
                _log.warning(f"对话习惯学习异常: {e}")

        threading.Thread(target=work, daemon=True).start()

    def _on_failed(self, err: str) -> None:
        if getattr(self, "_shutting_down", False):
            return
        self._stream_paint_timer.stop()
        self._stream_dirty = False
        self._clear_pending_confirm()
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
        self._busy = busy
        # 胶囊条上的圆钮:发送 ↑ / 生成中可点停 ■
        self.send_btn.setText("■" if busy else "↑")
        self.send_btn.setToolTip("停止生成" if busy else "发送（Enter）")
        self._sync_input_enabled()
        self._sync_send_enabled()
        if not busy:
            self.input.setFocus()
            self._schedule_always_listening(500)

    def _sync_input_enabled(self) -> None:
        background_recording = self._speech_recording and self._speech_always_cycle
        available = (
            not self._busy
            and not self._speech_recognizing
            and (not self._speech_recording or background_recording)
        )
        # 等待确认期间输入框保持可用：用户可以打字回答「可以/不行」
        if self._pending_confirm is not None:
            available = True
        self.input.setEnabled(available)
        self.clear_btn.setEnabled(available)
        self.mic_btn.setEnabled((not self._busy) and (not self._speech_recognizing))
        self._sync_send_enabled()

    def _sync_send_enabled(self) -> None:
        if not hasattr(self, "send_btn"):
            return
        if self._busy:
            stopping = self._cancel_event is not None and self._cancel_event.is_set()
            self.send_btn.setEnabled(not stopping)
            return
        blocking_recording = self._speech_recording and not self._speech_always_cycle
        if blocking_recording or self._speech_recognizing:
            self.send_btn.setEnabled(False)
            return
        has_text = bool(self.input.toPlainText().strip())
        self.send_btn.setEnabled((not self._busy) and has_text)

    def set_mode(self, mode: str) -> None:
        self._mode = "default"
        if not self._busy:
            self._set_status("就绪")

    def _set_status(self, text: str) -> None:
        model_label = self._model_status_label()
        body = f"{text} · {model_label}" if text else ""
        self.status_label.setText(body)
        self.status_label.setToolTip(model_label)
        # 空文本时整个藏起来:否则浮动形态下会在桌面上留一个空的小黑条
        self.status_label.setVisible(bool(body))

    def _model_status_label(self) -> str:
        try:
            settings = load_provider_settings()
            selected_id = settings.selected_provider_id
            providers = load_providers()
            active = None
            if selected_id:
                active = next(
                    (p for p in providers if p.id == selected_id and p.enabled),
                    None,
                )
            if active is None:
                active = next((p for p in providers if p.enabled), None)
            if active is not None:
                name = active.name or active.id or "模型"
                model = active.model or "未填写模型"
                return self._compact_label(f"{name} / {model}", 34)

            env_model = self._env_model_name()
            if env_model:
                return self._compact_label(f"环境变量 / {env_model}", 34)
            return "未配置模型"
        except Exception as e:  # noqa: BLE001
            return self._compact_label(f"模型状态未知：{e}", 34)

    def _env_model_name(self) -> str:
        from os import environ

        return environ.get("AI_MODEL", "")

    def _compact_label(self, text: str, limit: int) -> str:
        value = " ".join((text or "").split())
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 3)] + "..."

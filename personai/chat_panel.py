"""可嵌入的聊天面板（PySide6）——桌宠窗口展开后内嵌于其中。

从独立 ChatWindow 抽出的纯组件：深色气泡、流式逐字、后台线程补全。
不含窗口外壳，由 PetWindow 在展开时塞进布局。

设计语言照搬自 SimplePetViewer.css：用户=紫蓝渐变右对齐，
助手=半透明白左对齐，流式末尾闪烁光标。
"""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, Signal, QObject, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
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


class _Signals(QObject):
    delta = Signal(str)
    done = Signal(str, bool)
    failed = Signal(str)


class _Composer(QPlainTextEdit):
    """多行输入框：Enter 发送，Shift+Enter 保留换行。"""

    send_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(44)
        self.setMaximumHeight(88)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setPlaceholderText("和你的 AI 搭档说点什么…")
        self.setToolTip("Enter 发送，Shift+Enter 换行")

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            self.send_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _Bubble(QLabel):
    """单条消息气泡。role: 'user' | 'assistant'。"""

    def __init__(self, text: str, role: str) -> None:
        super().__init__(text)
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setMaximumWidth(300)
        if role == "user":
            self.setStyleSheet(
                f"background:{USER_GRAD}; color:white; padding:8px 12px;"
                "border-radius:12px; font-size:13px;"
            )
        else:
            self.setStyleSheet(
                f"background:{ASSISTANT_BG}; color:white; padding:8px 12px;"
                "border-radius:12px; font-size:13px;"
                "border:1px solid #3a3a46;"
            )


class ChatPanel(QWidget):
    """内嵌聊天面板。可被 PetWindow 在展开时加入布局。"""

    animation_requested = Signal(str)
    emotion_detected = Signal(str)  # LLM 回复开头的 [情绪] 标记 → Live2D 表情
    reply_finished = Signal(str)  # 完整回复文本(已剥情绪标记),用于 TTS 朗读
    voice_recording_started = Signal()  # 通知外层停止 TTS，避免录到桌宠自己的声音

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
        self._speech_restart_timer = QTimer(self)
        self._speech_restart_timer.setSingleShot(True)
        self._speech_restart_timer.timeout.connect(self._start_always_listening)
        # 情绪标记流式剥离:标记在最前几个 delta 里,先缓冲到能判定再上屏
        self._emotion_enabled = False
        self._emo_pending = False
        self._emo_buf = ""
        self._signals = _Signals()
        self._signals.delta.connect(self._append_delta)
        self._signals.done.connect(self._on_done)
        self._signals.failed.connect(self._on_failed)
        self._build_ui()
        self._schedule_always_listening(1200)

    def set_emotion_enabled(self, enabled: bool) -> None:
        """立绘支持表情时开启(window_pet 在构造后按 sprite 能力设置)。"""
        self._emotion_enabled = bool(enabled)

    def _build_ui(self) -> None:
        self.setStyleSheet("background:transparent;")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # —— 消息滚动区 ——
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setStyleSheet(
            "QScrollArea{background:#20202a;border-radius:10px;}"
            "QScrollBar:vertical{background:transparent;width:6px;}"
            "QScrollBar::handle:vertical{background:#5a5a66;border-radius:3px;}"
        )
        self.msg_container = QWidget()
        self.msg_container.setStyleSheet("background:transparent;")
        self.msg_layout = QVBoxLayout(self.msg_container)
        self.msg_layout.setContentsMargins(6, 6, 6, 6)
        self.msg_layout.setSpacing(8)
        self.msg_layout.addStretch(1)
        self.scroll.setWidget(self.msg_container)
        layout.addWidget(self.scroll, 1)

        # —— 状态行 ——
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color:#8e94a6; font-size:11px;")
        self.status_label.setWordWrap(True)
        status_row.addWidget(self.status_label, 1)
        self.retry_btn = QPushButton("重试")
        self.retry_btn.clicked.connect(self._retry_last)
        self.retry_btn.setVisible(False)
        self.retry_btn.setStyleSheet(
            "QPushButton{background:#2a2f3d; color:#f4d06f;"
            "border:1px solid #6b5c2b; border-radius:8px; padding:3px 10px; font-size:11px;}"
            "QPushButton:hover{background:#363b4b;}"
        )
        status_row.addWidget(self.retry_btn)
        self.clear_btn = QPushButton("清空")
        self.clear_btn.clicked.connect(self._clear_messages)
        self.clear_btn.setVisible(False)
        self.clear_btn.setStyleSheet(
            "QPushButton{background:#252936; color:#aeb5c8;"
            "border:1px solid #44495a; border-radius:8px; padding:3px 10px; font-size:11px;}"
            "QPushButton:hover{background:#303646;}"
            "QPushButton:disabled{color:#5c6270;}"
        )
        status_row.addWidget(self.clear_btn)
        layout.addLayout(status_row)

        # —— 输入栏 ——
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.input = _Composer()
        self.input.send_requested.connect(self._send)
        self.input.textChanged.connect(self._sync_send_enabled)
        self.input.setStyleSheet(
            f"QPlainTextEdit{{background:{INPUT_BG}; color:#f4f4f8;"
            "border:1px solid #5f6270; border-radius:10px;"
            "padding:7px 10px; font-size:12.5px;}"
            "QPlainTextEdit:focus{border:1px solid #78b4ff;}"
            "QScrollBar:vertical{background:transparent;width:5px;}"
            "QScrollBar::handle:vertical{background:#5a5a66;border-radius:2px;}"
        )
        bar.addWidget(self.input, 1)
        self.mic_btn = QPushButton("🎙")
        self.mic_btn.setFixedWidth(42)
        self.mic_btn.setToolTip("点击开始说话；停顿约 1 秒自动识别，再点可提前结束")
        self.mic_btn.clicked.connect(self._toggle_speech_input)
        self.mic_btn.setStyleSheet(
            "QPushButton{background:#253141;color:#8fd3ff;border:none;"
            "border-radius:10px;padding:6px;font-size:15px;}"
            "QPushButton:hover{background:#31445a;}"
            "QPushButton:disabled{color:#566777;}"
        )
        bar.addWidget(self.mic_btn)
        self.send_btn = QPushButton("发送")
        self.send_btn.clicked.connect(self._send)
        self.send_btn.setStyleSheet(
            "QPushButton{background:#263448; color:#8cb4ff;"
            "border:none; border-radius:10px; padding:6px 14px; font-size:12.5px;}"
            "QPushButton:hover{background:#31435c;}"
            "QPushButton:disabled{color:#5a6f99;}"
        )
        bar.addWidget(self.send_btn)
        layout.addLayout(bar)
        self._set_status("就绪")
        self._sync_send_enabled()

    # —— 对话循环 ——

    def focus_input(self) -> None:
        self.input.setFocus()

    def submit_text(self, text: str) -> bool:
        """供麦克风等外部输入直接发送。忙碌/空文本时返回 False。"""
        value = (text or "").strip()
        blocking_recording = self._speech_recording and not self._speech_always_cycle
        if self._busy or blocking_recording or self._speech_recognizing or not value:
            return False
        self._send_text(value, render_user=True)
        return True

    def _ensure_speech_input(self):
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

    def _always_listening_enabled(self) -> bool:
        cfg = load_app_config()
        return bool(
            cfg.get("speechInputEnabled", True)
            and cfg.get("speechAlwaysListeningEnabled", False)
        )

    def _schedule_always_listening(self, delay_ms: int = 450) -> None:
        if not self._always_listening_enabled() or self._speech_suspended:
            return
        self._speech_restart_timer.start(max(0, int(delay_ms)))

    def _start_always_listening(self) -> None:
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
        if not speech.start_recording(wait_forever=True):
            self._speech_always_cycle = False
            self._schedule_always_listening(1500)

    def set_speech_suspended(self, suspended: bool) -> None:
        """桌宠朗读期间暂停常驻监听，结束后自动恢复。"""
        self._speech_suspended = bool(suspended)
        if suspended:
            self._speech_restart_timer.stop()
            self._speech_always_cycle = False
            if self._speech_input is not None:
                self._speech_input.cancel()
        else:
            self._schedule_always_listening(300)

    def _toggle_speech_input(self) -> None:
        if self._busy or self._speech_recognizing:
            return
        if not load_app_config().get("speechInputEnabled", True):
            self._set_status("语音输入已在设置中关闭")
            return
        speech = self._ensure_speech_input()
        if speech is None:
            return
        if speech.is_recording:
            # 用户主动点按钮时按普通听写处理，不要求唤醒词。
            self._speech_always_cycle = False
            speech.stop_and_transcribe()
            return
        self._speech_always_cycle = False
        self.voice_recording_started.emit()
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
        was_always = self._speech_always_cycle
        self._speech_always_cycle = False
        _log.info("语音识别完成（%d 字，常驻=%s）", len(text), was_always)
        if was_always:
            from .speech_input import extract_wake_command

            cfg = load_app_config()
            words = cfg.get("speechWakeWords") or ["小喵", "悠小喵"]
            if isinstance(words, str):
                words = [x.strip() for x in words.replace("，", ",").split(",")]
            # KWS 声学唤醒已确认时不再做文本门槛:唤醒词音频没进 ASR,文本里通常没有它
            wake_confirmed = bool(
                self._speech_input is not None
                and getattr(self._speech_input, "last_cycle_wake_confirmed", False)
            )
            command = extract_wake_command(
                text,
                [str(x) for x in words],
                required=bool(cfg.get("speechWakeWordRequired", True))
                and not wake_confirmed,
            )
            if command is None:
                _log.info("常驻语音未命中唤醒词，忽略")
                self._set_status("常驻监听中 · 说“小喵”唤醒")
                self._schedule_always_listening(250)
                return
            text = command
        self._set_status(f"听到：{self._compact_label(text, 28)}")
        # recognizing_changed(False) 已先到达，因此这里可以直接发送。
        if not self.submit_text(text):
            self.input.setPlainText(text)
            self._schedule_always_listening()

    def _on_speech_failed(self, error: str) -> None:
        was_always = self._speech_always_cycle
        self._speech_always_cycle = False
        self._speech_recording = False
        self._speech_recognizing = False
        self.mic_btn.setText("🎙")
        self._set_status(error)
        self._sync_input_enabled()
        if was_always:
            self._schedule_always_listening(800)

    def _add_bubble(self, text: str, role: str) -> _Bubble:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        stack = QWidget()
        stack.setStyleSheet("background:transparent;")
        stack_layout = QVBoxLayout(stack)
        stack_layout.setContentsMargins(0, 0, 0, 0)
        stack_layout.setSpacing(3)
        speaker = QLabel("你" if role == "user" else "AI")
        speaker.setStyleSheet(
            "color:#9aa0b2; font-size:10.5px;"
            + ("padding-right:4px;" if role == "user" else "padding-left:4px;")
        )
        speaker.setAlignment(Qt.AlignmentFlag.AlignRight if role == "user" else Qt.AlignmentFlag.AlignLeft)
        bubble = _Bubble(text, role)
        stack_layout.addWidget(speaker)
        stack_layout.addWidget(bubble)
        if role == "user":
            row.addStretch(1)
            row.addWidget(stack)
        else:
            row.addWidget(stack)
            row.addStretch(1)
        wrapper = QWidget()
        wrapper.setStyleSheet("background:transparent;")
        wrapper.setLayout(row)
        self.msg_layout.insertWidget(self.msg_layout.count() - 1, wrapper)
        self.clear_btn.setVisible(True)
        self._scroll_to_bottom()
        return bubble

    def _scroll_to_bottom(self) -> None:
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))

    def _clear_messages(self) -> None:
        if self._busy:
            return
        self._messages.clear()
        self._last_failed_user = None
        self._remove_error_action()
        self.retry_btn.setVisible(False)
        while self.msg_layout.count() > 1:
            item = self.msg_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self.clear_btn.setVisible(False)
        self._set_status("就绪")

    def _send(self) -> None:
        if self._busy:
            self._stop_current()
            return
        text = self.input.toPlainText().strip()
        if not text:
            return
        self._send_text(text, render_user=True)

    def _send_text(self, text: str, *, render_user: bool) -> None:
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
        self.send_btn.setText("停止中")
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
            "QPushButton{background:#332b20; color:#f4d06f;"
            "border:1px solid #6b5c2b; border-radius:8px; padding:4px 10px; font-size:11px;}"
            "QPushButton:hover{background:#413523;}"
        )
        note = QLabel("上一条消息没有发送成功")
        note.setStyleSheet("color:#9aa0b2; font-size:11px;")
        layout.addWidget(retry)
        layout.addWidget(note)
        layout.addStretch(1)
        self.msg_layout.insertWidget(self.msg_layout.count() - 1, row)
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
            # 只读工具提示：有 tools 时让模型知道可以调用，而不是瞎编屏幕/文件内容
            try:
                from .tools.policy import load_tools_config

                tools_on = load_tools_config().enabled
            except Exception:  # noqa: BLE001
                tools_on = False
            if tools_on:
                system = (
                    system
                    + "\n\n你可以使用只读工具了解屏幕、代码改动、工作区文件与本地知识。"
                    "需要事实时先调用工具，不要编造看不到的内容。"
                )
            api_messages = [{"role": "system", "content": system}, *self._messages]

            full = ""
            if tools_on:
                try:
                    from .provider_client import complete_chat_result, resolve_model_config
                    from .tools.loop import run_tool_loop
                    from .tools.policy import load_tools_config
                    from .tools.registry import get_default_registry

                    cfg = resolve_model_config(self._mode)
                    tools_cfg = load_tools_config()

                    def complete_fn(messages, **kwargs):
                        return complete_chat_result(
                            messages,
                            mode=self._mode,
                            config=cfg,
                            tools=kwargs.get("tools"),
                            tool_choice=kwargs.get("tool_choice"),
                            should_stop=cancel_event.is_set,
                        )

                    def stream_fn(messages, **kwargs):
                        return stream_chat(
                            messages,
                            mode=self._mode,
                            config=cfg,
                            on_delta=kwargs.get("on_delta") or self._signals.delta.emit,
                            should_stop=kwargs.get("should_stop") or cancel_event.is_set,
                        )

                    full = run_tool_loop(
                        api_messages,
                        registry=get_default_registry(),
                        complete_fn=complete_fn,
                        stream_fn=stream_fn,
                        max_rounds=tools_cfg.max_rounds,
                        on_delta=self._signals.delta.emit,
                        should_stop=cancel_event.is_set,
                    )
                except Exception as tool_exc:  # noqa: BLE001
                    _log.warning("tool loop failed, fallback stream: %s", tool_exc)
                    full = ""

            if not full and not cancel_event.is_set():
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
        if self._cur_bubble:
            self._cur_bubble.setText(self._cur_text + "▍")
        self._scroll_to_bottom()

    def _on_done(self, full: str, canceled: bool = False) -> None:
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
        self._set_status("已停止" if canceled else "已回复")
        self.animation_requested.emit("serious" if canceled else "cheerful")
        if text and not canceled:
            self.reply_finished.emit(text)
            self._extract_memory_async(text)

    def _extract_memory_async(self, assistant_response: str) -> None:
        """对话完成后，后台抽取长期记忆。失败静默，绝不影响对话。"""
        last_user = next(
            (m["content"] for m in reversed(self._messages) if m["role"] == "user"),
            "",
        )
        if not last_user:
            return

        def work() -> None:
            try:
                memory.extract_from_conversation(last_user, assistant_response, self._mode)
            except Exception as e:  # noqa: BLE001
                _log.warning(f"记忆抽取线程异常: {e}")

        threading.Thread(target=work, daemon=True).start()

    def _on_failed(self, err: str) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            self._on_done(self._cur_text, True)
            return
        if self._cur_bubble:
            self._cur_bubble.setText(f"[出错] {err}")
            self._cur_bubble.setStyleSheet(
                "background:#3a2428; color:#ff6b6b;"
                "padding:8px 12px; border-radius:12px; font-size:13px;"
                "border:1px solid #b85151;"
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
        self.send_btn.setText("停止" if busy else "发送")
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
        self.status_label.setText(f"{text} · {model_label}")
        self.status_label.setToolTip(model_label)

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

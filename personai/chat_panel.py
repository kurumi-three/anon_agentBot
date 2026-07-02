"""可嵌入的聊天面板（PySide6）——桌宠窗口展开后内嵌于其中。

从独立 ChatWindow 抽出的纯组件：深色气泡、流式逐字、后台线程补全。
不含窗口外壳，由 PetWindow 在展开时塞进布局。

设计语言照搬自 SimplePetViewer.css：用户=紫蓝渐变右对齐，
助手=半透明白左对齐，流式末尾闪烁光标。
"""
from __future__ import annotations

import os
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
from .prompt_builder import build_system_prompt
from .provider_client import load_providers, stream_chat
from .settings_store import load_provider_settings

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

    def __init__(self, mode: str = "companion") -> None:
        super().__init__()
        self._mode = mode
        self._messages: list[dict] = []
        self._busy = False
        self._cur_bubble: _Bubble | None = None
        self._cur_text = ""
        self._last_failed_user: str | None = None
        self._error_action_widget: QWidget | None = None
        self._cancel_event: threading.Event | None = None
        self._signals = _Signals()
        self._signals.delta.connect(self._append_delta)
        self._signals.done.connect(self._on_done)
        self._signals.failed.connect(self._on_failed)
        self._build_ui()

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
        self.input.clear()
        self._remove_error_action()
        self.retry_btn.setVisible(False)
        self._last_failed_user = None
        self._cancel_event = threading.Event()
        self._messages.append({"role": "user", "content": text})
        if render_user:
            self._add_bubble(text, "user")

        self._cur_text = ""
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
            # 每轮按「最新用户消息 + 当前模式」重算 system 提示词：
            # 角色人设 + 命中的 pack 上下文。system 不进 self._messages，
            # 这样下一轮命中别的 pack 时不会残留上一轮的领域上下文。
            last_user = next(
                (m["content"] for m in reversed(self._messages) if m["role"] == "user"),
                "",
            )
            system = build_system_prompt(self._mode, last_user)
            api_messages = [{"role": "system", "content": system}, *self._messages]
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
        self._cur_text += delta
        if self._cur_bubble:
            self._cur_bubble.setText(self._cur_text + "▍")
        self._scroll_to_bottom()

    def _on_done(self, full: str, canceled: bool = False) -> None:
        text = full or self._cur_text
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
        self.input.setEnabled(not busy)
        self.clear_btn.setEnabled(not busy)
        self.send_btn.setText("停止" if busy else "发送")
        self._sync_send_enabled()
        if not busy:
            self.input.setFocus()

    def _sync_send_enabled(self) -> None:
        if not hasattr(self, "send_btn"):
            return
        if self._busy:
            stopping = self._cancel_event is not None and self._cancel_event.is_set()
            self.send_btn.setEnabled(not stopping)
            return
        has_text = bool(self.input.toPlainText().strip())
        self.send_btn.setEnabled((not self._busy) and has_text)

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        if not self._busy:
            self._set_status("就绪")

    def _set_status(self, text: str) -> None:
        mode_label = "工作模式" if self._mode == "work" else "伴侣模式"
        model_label = self._model_status_label()
        self.status_label.setText(f"{mode_label} · {text} · {model_label}")
        self.status_label.setToolTip(model_label)

    def _model_status_label(self) -> str:
        try:
            settings = load_provider_settings()
            selected_id = (
                settings.work_provider_id
                if self._mode == "work"
                else settings.companion_provider_id
            )
            selected_id = selected_id or settings.selected_provider_id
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
        if self._mode == "work":
            return os.environ.get("WORK_MODE_MODEL") or os.environ.get("AI_MODEL", "")
        if self._mode == "companion":
            return os.environ.get("COMPANION_MODE_MODEL") or os.environ.get("AI_MODEL", "")
        return os.environ.get("AI_MODEL", "")

    def _compact_label(self, text: str, limit: int) -> str:
        value = " ".join((text or "").split())
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 3)] + "..."

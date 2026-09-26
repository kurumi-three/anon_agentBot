"""QQ connection settings; save/restart IO stays off the Qt thread."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, CheckBox, LineEdit, PrimaryPushButton, SubtitleLabel

from . import settings_ui as sui
from .qq_channel import QQSettings, load_qq_settings, save_qq_settings
from .services.qq_channel_service import get_qq_channel_service


class _Signals(QObject):
    saved = Signal(bool, str)


class QQChannelPage(QWidget):
    def __init__(self, parent=None, *, service=None):
        super().__init__(parent)
        self.setObjectName('qqChannelPage')
        self.service = service or get_qq_channel_service()
        self._busy = False
        self._signals = _Signals(self)
        self._signals.saved.connect(self._saved)
        root = QVBoxLayout(self)
        root.setContentsMargins(*sui.page_margins())
        root.setSpacing(16)
        caption = CaptionLabel('使用手机 QQ 与当前桌宠聊天。电脑需要运行 PersonAI 和 NapCat。\n'
            '在 NapCat 中启用本机 WebSocket 服务端、设置 Access Token，再填写下方信息。')
        caption.setWordWrap(True)
        root.addWidget(caption)
        self.enabled = CheckBox('启用 QQ 私聊（只响应下面绑定的账号）')
        connection = self._section(root, 'qqConnectionCard', '连接服务')
        connection.addWidget(self.enabled)
        self.url = LineEdit()
        self.bot = LineEdit()
        self.owner = LineEdit()
        self.token = LineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText('首次填写；以后留空保留已存口令。Windows 使用系统加密保存。')
        connection.addWidget(CaptionLabel('NapCat WebSocket 地址'))
        connection.addWidget(self.url)
        account = self._section(root, 'qqAccountCard', '账号与授权')
        for label, widget in [('机器人登录的 QQ 号', self.bot),
                              ('你的 QQ 号（允许使用的账号）', self.owner), ('Access Token', self.token)]:
            account.addWidget(CaptionLabel(label))
            account.addWidget(widget)
        self.save_button = PrimaryPushButton('保存并连接 / 停用')
        self.save_button.clicked.connect(self._save)
        actions = QHBoxLayout()
        actions.addStretch(1)
        actions.addWidget(self.save_button)
        account.addLayout(actions)
        self.feedback = CaptionLabel('')
        self.status_label = CaptionLabel('')
        for widget in (self.feedback, self.status_label):
            widget.setTextFormat(Qt.TextFormat.PlainText)
            widget.setWordWrap(True)
            root.addWidget(widget)
        help_text = CaptionLabel('直接发文字即可连续聊天。命令：/帮助、/状态、/结果、/停止、/新对话。\n'
            '需要授权的工具操作仍在桌宠空间确认；暂不接收群聊、图片、文件或语音。\n'
            '停用 QQ 连接后，已开始的任务仍可在桌宠空间查看和停止。')
        help_text.setWordWrap(True)
        root.addWidget(help_text)
        root.addStretch(1)
        settings = load_qq_settings(with_token=False)
        self.enabled.setChecked(settings.enabled)
        self.url.setText(settings.url)
        self.bot.setText(settings.bot_id)
        self.owner.setText(settings.owner_id)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.refresh_status)
        self.refresh_status()

    def _section(self, root, name: str, title: str):
        card = QWidget()
        card.setObjectName(name)
        card.setStyleSheet(sui.panel_qss(name))
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        layout.addWidget(BodyLabel(title))
        root.addWidget(card)
        return layout

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_status()
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def refresh_status(self):
        status = self.service.status()
        label = {'disabled': '未启用', 'stopped': '已停止', 'connecting': '正在连接 NapCat',
                 'connected': '已连接', 'reconnecting': '连接中断，正在退避重连', 'failed': '连接未启动'}.get(status['state'], status['state'])
        error = {'missing_dependency': '请安装 requirements-qq.txt 中的依赖。',
                 'configuration_or_storage': '请检查账号、地址、加密口令和数据目录。',
                 'bot_mismatch': 'NapCat 登录账号与填写的机器人 QQ 不一致，请核对后重新保存。',
                 'authentication': 'NapCat 拒绝认证，请核对两边 Access Token 后重新保存。',
                 'redirect_refused': '地址返回了重定向；请填写 NapCat 的实际本机 WebSocket 地址。',
                 'connection_lost': '请确认 NapCat 已启动且 WebSocket 服务可用。',
                 'delivery_unconfirmed': '有回复未获发送回执，不会自动重发；可在 QQ 发 /结果。',
                 'reply_backlog': '待发送回复过多，暂不接收新请求。',
                 'storage_error': '消息存储失败，请检查数据目录。'}.get(status['error'], '')
        self.status_label.setText('连接状态：' + label + ('\n' + error if error else ''))

    def _save(self):
        if self._busy:
            return
        self._busy = True
        self.save_button.setEnabled(False)
        self.feedback.setText('正在保存…')
        settings = QQSettings(self.enabled.isChecked(), self.url.text(), self.bot.text(), self.owner.text())
        token = self.token.text().strip()
        signals, service = self._signals, self.service
        def work():
            try:
                save_qq_settings(settings, new_token=token)
                started = service.restart()
                ok, text = True, '已保存，正在应用连接设置。' if started else '已保存，旧连接尚在退出，请稍后再点保存。'
            except ValueError as exc:
                ok, text = False, str(exc)
            except Exception:
                ok, text = False, '保存失败：请检查安全口令存储或数据目录；口令不会以明文保存。'
            try:
                signals.saved.emit(ok, text)
            except RuntimeError:
                pass
        threading.Thread(target=work, name='qq-settings', daemon=True).start()

    def _saved(self, ok, text):
        self._busy = False
        self.save_button.setEnabled(True)
        if ok:
            self.token.clear()
        self.feedback.setText(text)
        self.refresh_status()

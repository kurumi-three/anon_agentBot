"""Native connection and server pet status window."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout


class RemotePetDialog(QDialog):
    def __init__(self, connection, parent=None):
        super().__init__(parent)
        self.connection = connection
        self.setWindowTitle("服务器桌宠")
        self.setMinimumWidth(380)
        layout = QVBoxLayout(self)
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        self.health_action = QPushButton("处理异常")
        self.health_action.clicked.connect(self._open_health)
        layout.addWidget(self.health_action)
        form = QFormLayout()
        layout.addLayout(form)
        self.url = QLineEdit(connection.base)
        self.url.setPlaceholderText("https://pet.example.com")
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("服务器地址", self.url)
        form.addRow("访问令牌", self.token)
        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        connect = QPushButton("连接并记住")
        self.disconnect = QPushButton("切回本机状态")
        connect.clicked.connect(self._connect)
        self.disconnect.clicked.connect(self._disconnect)
        buttons.addWidget(connect)
        buttons.addWidget(self.disconnect)
        self.token.returnPressed.connect(self._connect)
        connection.changed.connect(self.refresh)
        self.refresh()

    def _connect(self):
        try:
            self.connection.connect_server(self.url.text(), self.token.text())
        except (ValueError, OSError):
            self.error.setText("请检查地址、令牌和本机凭据存储。远程连接使用 HTTPS，本机转发地址可使用 HTTP。")
            return
        self.token.clear()
        self.error.clear()

    def _disconnect(self):
        try:
            self.connection.disconnect_server()
        except OSError:
            self.error.setText("清除本机连接凭据失败")
            return
        self.url.clear()
        self.token.clear()
        self.error.clear()

    def _open_health(self):
        issues = self.connection.health_issues
        if not issues:
            return
        page = issues[0]["actionPage"]
        if page == "server-connection" or not self.connection.open_health_page(page):
            self.token.setFocus()

    def refresh(self):
        c = self.connection
        lines = [c.status]
        if c.snapshot:
            s = c.snapshot
            lines.extend([s["name"] + " · " + s["label"], "心情 · " + s["moodLabel"]])
            if s.get("title"):
                lines.append("活动 · " + s["title"])
            if s.get("step"):
                lines.append("工具 · " + s["step"])
            if s.get("count"):
                lines.append(f"进行中的会话 · {s['count']}")
            if s.get("latest"):
                last = s["latest"]
                lines.append(last["label"] + " · " + last["title"])
            lines.append("最后同步 · " + s["asOf"])
        for issue in c.health_issues:
            prefix = "待处理" if (c.online and issue.get("fresh")) or issue["source"] == "remote.connection" else "上次异常"
            lines.append(prefix + " · " + issue["title"] + " · " + issue["message"])
            if issue.get("lastObservedAt") and not issue.get("fresh"):
                lines.append("最后确认 · " + issue["lastObservedAt"])
        self.health_action.setVisible(bool(c.health_issues))
        self.detail.setText("\n".join(lines))
        self.disconnect.setEnabled(bool(c.base) or c.status == "无法读取已保存的服务器连接")

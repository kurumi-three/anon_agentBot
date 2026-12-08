"""Read-only desktop subscription to a PersonAI server."""
from __future__ import annotations

import ipaddress
import json
from urllib.parse import quote, urlsplit

from PySide6.QtCore import QObject, QTimer, QUrl, QUrlQuery, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWebSockets import QWebSocket

from personai.common.secret_store import ProviderSecretStore
from personai.common.health import HealthReport, IncidentTracker, IncidentCursor, valid_health_snapshot
from personai.config import get_personai_dir


def server_url(value: str) -> str:
    value = value.strip()
    if any(c.isspace() or ord(c) < 32 or c == chr(92) for c in value):
        raise ValueError("服务器地址含无效字符")
    parts = urlsplit(value)
    host = parts.hostname
    if (not host or not parts.netloc or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or parts.path not in {"", "/", "/app", "/app/"}):
        raise ValueError("请填写服务器根地址，例如 https://pet.example.com")
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host == "localhost"
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise ValueError("请使用 HTTPS 地址，或使用 SSH 转发后的本机 HTTP 地址")
    if parts.port == 0:
        raise ValueError("端口无效")
    return parts.scheme + "://" + parts.netloc


def _profile(value: str | None = None) -> str:
    store = ProviderSecretStore(get_personai_dir() / "remote-pet-secrets.json", service="PersonAI-RemotePet")
    if store.backend == "keyring":
        if not store.available:
            raise OSError("无法访问系统钥匙环")
        import keyring
        try:
            if value is None:
                return keyring.get_password(store.service, "remotePet") or ""
            if value:
                keyring.set_password(store.service, "remotePet", value)
            elif keyring.get_password(store.service, "remotePet") is not None:
                keyring.delete_password(store.service, "remotePet")
        except keyring.errors.KeyringError as exc:
            raise OSError("无法访问系统钥匙环") from exc
    elif value is None:
        return store.load_all()[0].get("remotePet", "")
    else:
        store.update({"remotePet": value}, valid_ids={"remotePet"})
    return ""


def _valid_snapshot(data: dict) -> bool:
    last = data.get("latest")
    return (data.get("version") == 1 and data.get("state") in ("working", "waiting", "sleeping", "idle")
            and all(isinstance(data.get(key), str) for key in
                    ("name", "label", "asOf", "title", "step", "moodLabel", "waitingId"))
            and type(data.get("count")) is int and isinstance(last, dict)
            and (not last or all(isinstance(last.get(key), str) for key in ("id", "title", "label"))))


class RemotePetConnection(QObject):
    changed = Signal()
    notice = Signal(str)
    health_notice = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.network = QNetworkAccessManager(self)
        self.base = ""
        self._token = ""
        self.status = "使用本机状态"
        self.snapshot = {}
        self.online = False
        self._epoch = 0
        self._refresh_pending = False
        self._reply = None
        self._ticket_reply = None
        self._socket = None
        self._last_turn = None
        self._last_wait = ""
        self._connection_health = IncidentTracker()
        self._health_cursor = IncidentCursor()
        self.server_health = {"checkedAt": "", "incidents": [], "recent": []}
        self.poll = QTimer(self)
        self.poll.setInterval(15000)
        self.poll.timeout.connect(self.refresh)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(450)
        self.debounce.timeout.connect(self.refresh)

    def restore(self):
        try:
            raw = _profile()
            if raw:
                profile = json.loads(raw)
                self.connect_server(profile["url"], profile["token"], remember=False)
        except (OSError, ValueError, KeyError, TypeError):
            self.status = "无法读取已保存的服务器连接"
            self.changed.emit()

    def connect_server(self, base: str, token: str, *, remember: bool = True):
        base = server_url(base)
        token = token.strip()
        if not token or not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
            raise ValueError("请输入服务器的访问令牌")
        if remember:
            _profile(json.dumps({"url": base, "token": token}))
        previous_connection = self._connection_health if self.base == base else None
        self.stop()
        if previous_connection is not None:
            previous_connection.mark_stale()
            self._connection_health = previous_connection
        self.base, self._token = base, token
        self.status = "正在连接服务器"
        self.changed.emit()
        self.poll.start()
        self.refresh()

    def disconnect_server(self):
        _profile("")
        self.stop()
        self.changed.emit()

    def stop(self):
        self._epoch += 1
        self._refresh_pending = False
        self.base, self._token = "", ""
        self.online = False
        self.snapshot = {}
        self._last_turn, self._last_wait = None, ""
        self._connection_health = IncidentTracker()
        self._health_cursor = IncidentCursor()
        self.server_health = {"checkedAt": "", "incidents": [], "recent": []}
        self.status = "使用本机状态"
        self.poll.stop()
        self.debounce.stop()
        self._close_stream()
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()

    def _close_stream(self):
        sock, self._socket = self._socket, None
        if sock is not None:
            sock.abort()
            sock.deleteLater()
        ticket, self._ticket_reply = self._ticket_reply, None
        if ticket is not None:
            ticket.abort()

    @property
    def health_issues(self):
        return self._connection_health.snapshot()["incidents"] + self.server_health["incidents"]

    def _observe_connection(self, state, message="", *, immediate=False):
        report = HealthReport("remote.connection", state, "服务器连接", "server.connection",
                              "error" if immediate else "warning", message,
                              "server-connection", 0.0 if immediate else 30.0)
        for incident in self._connection_health.update([report]):
            self.health_notice.emit(incident)

    def open_health_page(self, page):
        from PySide6.QtGui import QDesktopServices

        # Only a page from an authenticated health snapshot may open on this server.
        if not self.online or page not in {item["actionPage"] for item in
                                         self.server_health["incidents"] + self.server_health["recent"]}:
            return False
        url = self.base + "/admin/?page=" + quote(page, safe="") + "#token=" + quote(self._token, safe="")
        return QDesktopServices.openUrl(QUrl(url))

    def _request(self, path: str):
        req = QNetworkRequest(QUrl(self.base + path))
        req.setRawHeader(b"Authorization", b"Bearer " + self._token.encode("ascii"))
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        req.setTransferTimeout(8000)
        return req

    def refresh(self):
        if not self.base or not self.poll.isActive():
            return
        if self._reply is not None:
            self._refresh_pending = True
            return
        epoch = self._epoch
        reply = self.network.get(self._request("/api/v1/workbench/pet-status"))
        self._reply = reply
        reply.finished.connect(lambda: self._received(reply, epoch))

    @staticmethod
    def _payload(reply):
        if reply.error() != QNetworkReply.NetworkError.NoError or reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) not in (200, 201):
            return {}
        try:
            envelope = json.loads(bytes(reply.readAll()))
            if isinstance(envelope, dict) and envelope.get("ok") is True and isinstance(envelope.get("data"), dict):
                return envelope["data"]
        except (ValueError, UnicodeError):
            pass
        return {}

    def _received(self, reply, epoch):
        reply.deleteLater()
        if epoch != self._epoch or reply is not self._reply:
            return
        self._reply = None
        data = self._payload(reply)
        code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if self._refresh_pending:
            self._refresh_pending = False
            self.debounce.start()
        if not _valid_snapshot(data):
            self.online = False
            for incident in self.server_health['incidents']:
                incident['fresh'] = False
            self.status = {401: "令牌失效，请重新连接", 403: "访问被拒绝", 404: "服务器需要更新"}.get(code, "服务器离线，正在重连")
            self._observe_connection("failed", self.status, immediate=code in {401, 403, 404})
            if code in {401, 403}:
                self.poll.stop()
                self.debounce.stop()
                self.snapshot = {}
                self.server_health = {"checkedAt": "", "incidents": [], "recent": []}
            self._close_stream()
            self.changed.emit()
            return
        self.online = True
        self.snapshot = data
        self.status = "已连接服务器"
        self._observe_connection("healthy")
        health = data.get("health")
        if valid_health_snapshot(health):
            self.server_health = health
            for incident in self._health_cursor.consume(health):
                self.health_notice.emit(incident)
        else:
            for incident in self.server_health["incidents"]:
                incident["fresh"] = False
        self.changed.emit()
        last = data.get("latest") or {}
        finished_id = last.get("id", "")
        if self._last_turn is not None and finished_id and finished_id != self._last_turn:
            self.notice.emit(f"{last.get('label', '任务已结束')} · {last.get('title', '')}")
        self._last_turn = finished_id
        waiting = data.get("waitingId", "")
        if waiting and waiting != self._last_wait:
            self.notice.emit("等待你处理 · " + data.get("title", ""))
        self._last_wait = waiting
        if self._socket is None and self._ticket_reply is None:
            ticket = self.network.post(self._request("/api/v1/auth/ws-ticket"), b"")
            self._ticket_reply = ticket
            ticket.finished.connect(lambda: self._open_stream(ticket, epoch))

    def _open_stream(self, reply, epoch):
        reply.deleteLater()
        if epoch != self._epoch or self._ticket_reply is not reply:
            return
        self._ticket_reply = None
        ticket = self._payload(reply).get("ticket")
        if not isinstance(ticket, str) or not ticket:
            return
        url = QUrl(self.base + "/api/v1/events")
        url.setScheme("wss" if url.scheme() == "https" else "ws")
        query = QUrlQuery()
        query.addQueryItem("ticket", ticket)
        url.setQuery(query)
        sock = QWebSocket(parent=self)
        self._socket = sock

        def schedule():
            if self._socket is sock and not self.debounce.isActive():
                self.debounce.start()

        def received(text):
            if self._socket is not sock:
                return
            try:
                packet = json.loads(text)
            except ValueError:
                return
            if not isinstance(packet, dict):
                return
            event = packet.get("data")
            name = event.get("type", "") if isinstance(event, dict) else ""
            if packet.get("type") in {"resync_required", "hello"} or str(name).startswith(
                ("agent.turn.", "agent.session.", "agent.interaction.", "agent.runtime.interaction", "agent.tool.updated", "task.", "service.health.")
            ):
                schedule()

        def dropped(*_):
            if self._socket is sock:
                self._socket = None
                sock.deleteLater()

        sock.textMessageReceived.connect(received)
        sock.disconnected.connect(dropped)
        error_signal = getattr(sock, "errorOccurred", None)
        if error_signal is not None:
            error_signal.connect(dropped)
        sock.open(url)

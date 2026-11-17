"""Standalone Web management window and queued desktop bridge.

The management UI remains a Web application, but it is hosted in its own
QtWebEngine window. This keeps the local API/frontend boundary while avoiding
an external browser tab for normal desktop use.
"""
from __future__ import annotations

import threading
import uuid
from urllib.parse import quote

from PySide6.QtCore import QObject, Qt, QUrl, QUrlQuery, Signal, Slot
from PySide6.QtWidgets import QMessageBox

from personai.common import event_bus

PAGES = {'overview': 'settings', 'coding': 'projects', 'models': 'settings', 'settings': 'settings', 'memory': 'memories', 'memories': 'memories',
         'pet': 'appearance', 'workspace': 'projects', 'system': 'diagnostics',
         'workspaces': 'projects', 'projects': 'projects',
         # 0020: the "工具权限" page is gone; its old links open the system section.
         'capabilities': 'diagnostics', 'permissions': 'diagnostics',
         **{key: key for key in ('logs', 'usage', 'vision', 'speech', 'appearance',
             'recall', 'packs', 'plugins', 'data', 'diagnostics', 'deliveries',
             'behavior', 'privacy', 'execution')}}
_preview_lock = threading.RLock()
_previews = {}
_desktop_count = 0


def page_target(page):
    """The admin page a desktop request opens: a core page, or one an installed
    official plugin declares (decision 0017); None when neither."""
    if page in PAGES:
        return PAGES[page]
    from personai.plugins import official, package_hooks
    declared = package_hooks.page(page)
    return declared.id if declared is not None and official.is_available(declared.owner) else None


def admin_url(service, page='models', *, embedded: bool = False):
    target = page_target(page)
    if target is None:
        raise ValueError('未知的管理页面')
    if not service.running or not service._admin_token:
        raise ValueError('管理后台尚未启动')
    host = service.settings.host
    if host == '0.0.0.0':
        host = '127.0.0.1'
    elif host == '::':
        host = '::1'
    if ':' in host:
        host = '[' + host + ']'
    entry = '/admin/embed' if embedded else '/admin/'
    return f'http://{host}:{service.settings.port}{entry}?page={target}#token={quote(service._admin_token, safe="")}'


def ensure_admin_url(page='models', *, embedded: bool = False):
    if page_target(page) is None:
        raise ValueError('未知的管理页面')
    from dataclasses import replace
    from personai.services.agent_api_service import get_agent_api_service

    service = get_agent_api_service()
    if not service.settings.enabled:
        service.settings = replace(service.settings, enabled=True)
    if not service.start() or not service.wait_until_ready(12):
        raise ValueError('Web 后台启动失败。请检查端口是否被占用，以及 是否已执行 uv sync --locked。')
    return admin_url(service, page, embedded=embedded)


class AdminLauncher(QObject):
    _ready = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._busy = False
        self._closed = False
        self._window = None
        self._requested_page = None
        self._ready.connect(self._open, Qt.ConnectionType.QueuedConnection)

    def close(self):
        self._closed = True
        window = self._window
        self._window = None
        if window is not None:
            window.shutdown()

    def open(self, page=None):
        if page is not None and page_target(page) is None:
            raise ValueError('未知的管理页面')
        if self._closed:
            return
        self._requested_page = page
        if self._busy:
            return
        self._busy = True

        def start():
            url, error = '', ''
            try:
                url = ensure_admin_url(self._requested_page or 'models')
            except Exception as exc:
                error = str(exc) if isinstance(exc, ValueError) else '无法启动管理后台，请查看运行日志。'
            try:
                self._ready.emit(url, error)
            except RuntimeError:
                pass
        threading.Thread(target=start, name='admin-open', daemon=True).start()

    @Slot(str, str)
    def _open(self, url, error):
        self._busy = False
        if self._closed:
            return
        if not error:
            try:
                page = page_target(self._requested_page) if self._requested_page else None
                target = QUrl(url)
                if page is not None:
                    query = QUrlQuery(target)
                    query.removeAllQueryItems('page')
                    query.addQueryItem('page', page)
                    target.setQuery(query)
                from personai.admin.window import AdminWindow

                if self._window is None:
                    # Keep this as a top-level window so it has its own taskbar
                    # entry; AdminLauncher is a QObject, not a QWidget parent.
                    self._window = AdminWindow()
                self._window.open_url(target.toString(), page=page)
            except Exception:
                from personai.common.log import get_logger
                get_logger('admin').exception('无法创建 Web 管理窗口')
                error = '无法创建 Web 管理窗口，请查看运行日志。'
        if error:
            QMessageBox.warning(None, 'Web 管理后台', error)


def preview_voice(text):
    if not text.strip() or len(text) > 500:
        raise ValueError('试听文字需为 1–500 字')
    with _preview_lock:
        if not _desktop_count:
            raise ValueError('语音试听需要桌宠正在运行')
        if any(r['state'] in {'pending', 'preparing', 'synthesizing', 'playing'} for r in _previews.values()):
            raise ValueError('已有试听在进行，请先停止')
        request_id = uuid.uuid4().hex
        if len(_previews) >= 100:
            _previews.pop(next(iter(_previews)))
        _previews[request_id] = {'id': request_id, 'state': 'pending', 'message': '等待桌宠播放'}
    event_bus.publish('admin.voice_preview', {'id': request_id, 'text': text}, source='admin')
    return preview_status(request_id)


def preview_status(request_id):
    with _preview_lock:
        if request_id not in _previews:
            raise ValueError('试听记录不存在')
        return dict(_previews[request_id])


def cancel_preview(request_id):
    preview_status(request_id)
    event_bus.publish('admin.voice_cancel', {'id': request_id}, source='admin')
    return {'message': '已请求停止试听'}


class DesktopAdminBridge(QObject):
    _received = Signal(object)

    def __init__(self, tray):
        super().__init__(tray)
        global _desktop_count
        self._tray = tray
        self._closed = False
        self._received.connect(self._handle, Qt.ConnectionType.QueuedConnection)
        self._unsubscribe = event_bus.subscribe(self._received.emit, event_types={
            'admin.settings_changed', 'admin.voice_preview', 'admin.voice_cancel'})
        if hasattr(tray._pet, 'tts_preview_state'):
            tray._pet.tts_preview_state.connect(self._voice_state)
        with _preview_lock:
            _desktop_count += 1

    @Slot(object)
    def _handle(self, event):
        if self._closed:
            return
        tray, payload = self._tray, event['payload']
        try:
            if event['type'] == 'admin.settings_changed':
                section = payload.get('section')
                if section == 'models':
                    tray._pet.chat.refresh_model_status()
                elif section == 'vision' and callable(tray._on_vision_changed):
                    tray._on_vision_changed()
                elif section == 'projects' and callable(tray._on_workspace_changed):
                    tray._on_workspace_changed()
                elif section == 'appearance':
                    from personai.desktop.qt_runtime import install_theme
                    install_theme()
                bridge = getattr(tray._task_canvas, 'bridge', None)
                if bridge is not None:
                    bridge._publish_snapshot_now()
            elif event['type'] == 'admin.voice_preview':
                from personai.config import load_app_config
                tray._pet.preview_voice(payload['id'], payload['text'], load_app_config())
            else:
                tray._pet.cancel_voice_preview(payload['id'])
        except Exception:
            from personai.common.log import get_logger
            get_logger('admin').exception('应用 Web 管理操作失败')
            if event['type'] == 'admin.voice_preview':
                self._voice_state(payload['id'], 'failed', '桌宠试听失败，请检查日志。')

    @Slot(str, str, str)
    def _voice_state(self, request_id, state, message):
        with _preview_lock:
            if request_id in _previews:
                _previews[request_id].update(state=state, message=message)

    def close(self):
        global _desktop_count
        if not self._closed:
            self._closed = True
            self._unsubscribe()
            with _preview_lock:
                _desktop_count -= 1

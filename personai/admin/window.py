"""The Web console in a reusable, independent desktop window."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt, QUrl
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QFileDialog, QLabel, QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)
from shiboken6 import delete


class _AdminPage(QWebEnginePage):
    """Keep the management window on its API origin, without a native bridge."""

    origin = None

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        if url.scheme() == 'blob':  # authenticated backup download
            return True
        return self.origin == (url.scheme(), url.host(), url.port())


class AdminWindow(QMainWindow):
    def __init__(self):
        # No desktop-pet parent: this window has its own taskbar/Alt-Tab entry.
        super().__init__(None)
        self._closing = False
        self._loaded = False
        self._connection = None
        self._target = QUrl()
        self._pending_page = None
        self.setWindowTitle('PersonAI 管理后台')
        self.setMinimumSize(800, 560)
        self.resize(1280, 820)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)

        self._stack = QStackedWidget(self)
        self.setCentralWidget(self._stack)
        # An unnamed profile is off the record: token, cache and history stay
        # in memory, separate from both Harness and the user's browser.
        self._profile = QWebEngineProfile(self)
        self._view = QWebEngineView(self)
        self._page = _AdminPage(self._profile, self._view)
        self._view.setPage(self._page)
        self._stack.addWidget(self._view)
        self._view.loadStarted.connect(self._loading)
        self._view.loadFinished.connect(self._load_finished)
        self._page.renderProcessTerminated.connect(lambda *_: self._load_finished(False))
        self._profile.downloadRequested.connect(self._download)

        self._error = QWidget(self)
        layout = QVBoxLayout(self._error)
        layout.addStretch()
        message = QLabel('管理页面暂时无法打开。请确认本机服务可用后重试。')
        message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(message)
        retry = QPushButton('重新加载')
        retry.clicked.connect(lambda: self._view.setUrl(self._target))
        layout.addWidget(retry, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addStretch()
        self._stack.addWidget(self._error)

    def open_url(self, url: str, *, page: str | None = None) -> None:
        if self._closing:
            return
        target = QUrl(url)
        connection = (target.scheme(), target.host(), target.port(), target.path(), target.fragment())
        if connection != self._connection or self._stack.currentWidget() is self._error:
            self._connection = connection
            self._target = target
            self._pending_page = page
            self._loaded = False
            self._page.origin = connection[:3]
            self._view.setUrl(target)
        elif page is not None:
            self._pending_page = page
            if self._loaded:
                self._navigate()
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def _loading(self):
        self._loaded = False
        self._stack.setCurrentWidget(self._view)
        self.statusBar().showMessage('正在加载管理后台…')

    def _load_finished(self, ok):
        if self._closing:
            return
        self._loaded = ok
        self.statusBar().clearMessage()
        self._stack.setCurrentWidget(self._view if ok else self._error)
        if ok:
            self._navigate()

    def _navigate(self):
        if self._pending_page is not None:
            page, self._pending_page = self._pending_page, None
            self._page.runJavaScript(
                "window.dispatchEvent(new CustomEvent('personai:admin-navigate', {detail: "
                + json.dumps(page) + "}));"
            )

    def _download(self, request):
        if self._closing or request.page() is not self._page:
            request.cancel()
            return
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        suggested = Path(folder) / Path(request.suggestedFileName()).name
        filename, _ = QFileDialog.getSaveFileName(self, '保存备份', str(suggested), 'ZIP 备份 (*.zip)')
        if not filename:
            request.cancel()
            return
        target = Path(filename)
        request.setDownloadDirectory(str(target.parent))
        request.setDownloadFileName(target.name)
        request.isFinishedChanged.connect(lambda: self._download_finished(request))
        request.accept()
        self.statusBar().showMessage('正在保存备份…')

    def _download_finished(self, request):
        if self._closing or not request.isFinished():
            return
        state = request.state()
        if state == request.DownloadState.DownloadCompleted:
            self.statusBar().showMessage('备份已保存', 6000)
        elif state == request.DownloadState.DownloadInterrupted:
            self.statusBar().showMessage('备份保存失败：' + request.interruptReasonString())
        else:
            self.statusBar().clearMessage()

    def closeEvent(self, event):
        # WA_DeleteOnClose is false: accepting closes/hides the window while
        # retaining the page and drafts. Ignoring also vetoes QApplication.quit
        # when it asks visible windows to close, preventing the pet from exiting.
        event.accept()

    def shutdown(self):
        if self._closing:
            return
        self._closing = True
        self.close()
        self._view.stop()
        self._stack.removeWidget(self._view)
        # aboutToQuit may have no event loop left for deferred page destruction.
        # Delete pages before their profile to let Chromium release resources.
        delete(self._page)
        delete(self._view)
        delete(self._profile)
        self._page = self._view = self._profile = None
        self._connection = None
        self._target = QUrl()
        self.deleteLater()

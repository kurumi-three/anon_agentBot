"""统一设置中心：带侧栏导航的 FluentWindow。

托盘「⚙ 设置」打开此窗口。外观跟随系统深浅色；子页共用 settings_ui 主题色。
信号转发：
- vision_settings_changed（模型页）→ 重启 vision_watcher
- tts_preview_requested（模型页）→ 主桌宠 VoicePlayer
- active_changed（项目页）→ 重启 code_watcher
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor

from qfluentwidgets import (
    FluentIcon as FIF,
    FluentWindow,
    NavigationItemPosition,
    SingleDirectionScrollArea,
    Theme,
    setTheme,
    setThemeColor,
)

from .settings_dialog import ModelSettingsPage
from .capabilities_page import CapabilitiesPage
from .workspaces_dialog import WorkspacesPage
from .packs_dialog import PacksPage
from .plugins_page import PluginsPage
from .memory_dialog import MemoryPage
from .data_page import DataPage
from .diagnostics_page import DiagnosticsPage


def _make_icon() -> QIcon:
    """与托盘同款的运行时图标，避免依赖 assets。"""
    pm = QPixmap(32, 32)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(59, 130, 246))
    p.setPen(QColor(0, 0, 0, 0))
    p.drawEllipse(2, 2, 28, 28)
    p.setPen(QColor(255, 255, 255))
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "AI")
    p.end()
    return QIcon(pm)


class SettingsCenter(FluentWindow):
    """侧栏导航：模型 / 项目 / 知识包 / 记忆 / 数据 / 运行状态。"""

    vision_settings_changed = Signal()
    active_changed = Signal()
    tts_preview_requested = Signal(str, str, object)
    tts_preview_cancel_requested = Signal(str)
    closed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        setTheme(Theme.AUTO)
        # 统一强调色，列表选中与主按钮更协调
        try:
            setThemeColor("#3b82f6")
        except Exception:  # noqa: BLE001
            pass

        self.setWindowTitle("PersonAI 设置")
        self.setWindowIcon(_make_icon())
        self.resize(980, 680)
        self.setMinimumSize(780, 520)

        self.model_page = ModelSettingsPage(self)
        self.capabilities_page = CapabilitiesPage(self)
        self.workspaces_page = WorkspacesPage(self)
        self.packs_page = PacksPage(self)
        self.plugins_page = PluginsPage(self)
        self.memory_page = MemoryPage(self)
        self.data_page = DataPage(self)
        self.diagnostics_page = DiagnosticsPage(self)

        # 模型页自带内部滚动，直接挂；其它页包一层竖向滚动
        self.addSubInterface(self.model_page, FIF.ROBOT, "模型与能力")
        self.addSubInterface(
            self._wrap_scroll(self.capabilities_page, "capabilitiesScroll"),
            FIF.DEVELOPER_TOOLS,
            "能力开关",
        )
        self.addSubInterface(
            self._wrap_scroll(self.workspaces_page, "workspacesScroll"),
            FIF.FOLDER,
            "项目",
        )
        self.addSubInterface(
            self._wrap_scroll(self.packs_page, "packsScroll"),
            FIF.BOOK_SHELF,
            "知识包",
        )
        self.addSubInterface(
            self._wrap_scroll(self.plugins_page, "pluginsScroll"),
            FIF.DEVELOPER_TOOLS,
            "插件",
        )
        self.addSubInterface(
            self._wrap_scroll(self.memory_page, "memoryScroll"),
            FIF.HISTORY,
            "长期记忆",
        )
        self.addSubInterface(
            self._wrap_scroll(self.data_page, "dataScroll"),
            FIF.ZIP_FOLDER,
            "数据",
        )
        self.addSubInterface(
            self._wrap_scroll(self.diagnostics_page, "diagnosticsScroll"),
            FIF.INFO,
            "运行状态",
            NavigationItemPosition.BOTTOM,
        )

        self.model_page.vision_settings_changed.connect(self.vision_settings_changed)
        self.model_page.tts_preview_requested.connect(
            self.tts_preview_requested.emit
        )
        self.model_page.tts_preview_cancel_requested.connect(
            self.tts_preview_cancel_requested.emit
        )
        self.workspaces_page.active_changed.connect(self.active_changed)

    def set_tts_preview_state(
        self,
        request_id: str,
        state: str,
        message: str,
    ) -> None:
        self.model_page.handle_tts_preview_state(
            request_id,
            state,
            message,
        )

    def _wrap_scroll(self, page, object_name: str) -> SingleDirectionScrollArea:
        scroll = SingleDirectionScrollArea(self, orient=Qt.Orientation.Vertical)
        scroll.setObjectName(object_name)
        scroll.setWidget(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(SingleDirectionScrollArea.Shape.NoFrame)
        scroll.enableTransparentBackground()
        return scroll

    def closeEvent(self, event) -> None:
        self.closed.emit()
        super().closeEvent(event)

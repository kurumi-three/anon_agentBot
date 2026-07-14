"""统一设置中心：一个带侧栏导航的 FluentWindow，收纳设置子页。

托盘原来的 4 个菜单项（模型设置 / 项目 / 知识包 / 长期记忆）收敛成一个「⚙ 设置」，
点开就是这个窗口；左侧侧栏切页。外观走 Fluent（跟随系统深浅色），但底层读写仍是
各子页里手写的 JSON 逻辑（方案 A：只借外观）。

两个会触发 watcher 重启的信号在这里向上转发，托盘照旧接：
- `vision_settings_changed`（模型页）→ 重启 vision_watcher
- `active_changed`（项目页）→ 重启 code_watcher
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor

from qfluentwidgets import (
    FluentIcon as FIF,
    FluentWindow,
    SingleDirectionScrollArea,
    Theme,
    setTheme,
)

from .settings_dialog import ModelSettingsPage
from .workspaces_dialog import WorkspacesPage
from .packs_dialog import PacksPage
from .memory_dialog import MemoryPage
from .data_page import DataPage
from .diagnostics_page import DiagnosticsPage


def _make_icon() -> QIcon:
    """与托盘同款的运行时图标，避免依赖 assets。"""
    pm = QPixmap(32, 32)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(80, 120, 200))
    p.setPen(QColor(0, 0, 0, 0))
    p.drawEllipse(2, 2, 28, 28)
    p.setPen(QColor(255, 255, 255))
    from PySide6.QtCore import Qt

    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "AI")
    p.end()
    return QIcon(pm)


class SettingsCenter(FluentWindow):
    """侧栏导航的设置中心，聚合模型 / 项目 / 知识包 / 记忆 / 数据 / 运行状态。"""

    vision_settings_changed = Signal()  # 转发自模型页
    active_changed = Signal()           # 转发自项目页
    closed = Signal()                   # 关窗时发，供托盘置空句柄、下次重建拿最新数据

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        setTheme(Theme.AUTO)  # 跟随 Win11 系统深浅色

        self.setWindowTitle("设置")
        self.setWindowIcon(_make_icon())
        self.resize(860, 600)  # 仅初始尺寸，不设最小限制，用户可自由缩放

        # —— 子页 ——
        self.model_page = ModelSettingsPage(self)
        self.workspaces_page = WorkspacesPage(self)
        self.packs_page = PacksPage(self)
        self.memory_page = MemoryPage(self)
        self.data_page = DataPage(self)
        self.diagnostics_page = DiagnosticsPage(self)

        # 每页包一层竖向滚动区：内容超出就滚动，而不是把窗口最小尺寸顶大，
        # 这样窗口可以自由拉大拉小（含拉到比内容还小）。
        self.addSubInterface(self.model_page, FIF.ROBOT, "模型设置")
        self.addSubInterface(
            self._wrap_scroll(self.workspaces_page, "workspacesScroll"), FIF.FOLDER, "项目"
        )
        self.addSubInterface(
            self._wrap_scroll(self.packs_page, "packsScroll"), FIF.BOOK_SHELF, "知识包"
        )
        self.addSubInterface(
            self._wrap_scroll(self.memory_page, "memoryScroll"), FIF.HISTORY, "长期记忆"
        )
        self.addSubInterface(
            self._wrap_scroll(self.data_page, "dataScroll"), FIF.ZIP_FOLDER, "数据"
        )
        self.addSubInterface(
            self._wrap_scroll(self.diagnostics_page, "diagnosticsScroll"), FIF.INFO, "运行状态"
        )

        # —— 信号→信号直连转发，托盘照旧接 ——
        self.model_page.vision_settings_changed.connect(self.vision_settings_changed)
        self.workspaces_page.active_changed.connect(self.active_changed)

    def _wrap_scroll(self, page, object_name: str) -> SingleDirectionScrollArea:
        """把子页包进竖向滚动区。滚动区作为侧栏路由的目标控件，需唯一 objectName。"""
        scroll = SingleDirectionScrollArea(self, orient=Qt.Orientation.Vertical)
        scroll.setObjectName(object_name)
        scroll.setWidget(page)
        scroll.setWidgetResizable(True)  # 内容宽度跟随视口，只竖向滚动
        scroll.setFrameShape(SingleDirectionScrollArea.Shape.NoFrame)
        scroll.enableTransparentBackground()
        return scroll

    def closeEvent(self, event) -> None:
        self.closed.emit()
        super().closeEvent(event)

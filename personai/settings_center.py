"""Lazy settings workspace, embedded alongside the existing Web workspace."""
from __future__ import annotations

from importlib import import_module

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QStackedWidget, QVBoxLayout, QWidget,
)
from qfluentwidgets import FluentIcon as FIF, Theme, setTheme, setThemeColor

from . import settings_ui as sui, theme_presets


# Only these page keys can be opened through the desktop bridge.
SETTINGS_PAGES = {
    "models": ("模型与感知", "连接模型，配置语音、屏幕感知与桌宠形象。", "settings_dialog", "ModelSettingsPage", FIF.ROBOT),
    "capabilities": ("能力开关", "选择桌宠可以使用的能力与自动行为。", "capabilities_page", "CapabilitiesPage", FIF.DEVELOPER_TOOLS),
    "appearance": ("外观", "为整个桌宠空间选择配色与明暗。", "appearance_page", "AppearancePage", FIF.PALETTE),
    "qq": ("QQ 连接", "管理 QQ 私聊连接与允许访问的账号。", "qq_channel_page", "QQChannelPage", FIF.CHAT),
    "workspaces": ("项目", "管理当前项目与桌宠工作的目录。", "workspaces_dialog", "WorkspacesPage", FIF.FOLDER),
    "packs": ("知识包", "整理桌宠可以查阅的资料。", "packs_dialog", "PacksPage", FIF.BOOK_SHELF),
    "memory": ("长期记忆", "查看和维护桌宠记住的信息。", "memory_dialog", "MemoryPage", FIF.HISTORY),
    "plugins": ("插件", "安装、启用与管理扩展能力。", "plugins_page", "PluginsPage", FIF.DEVELOPER_TOOLS),
    "data": ("数据管理", "备份、恢复与管理本地数据。", "data_page", "DataPage", FIF.ZIP_FOLDER),
    "diagnostics": ("运行状态", "检查连接、后台服务与异常信息。", "diagnostics_page", "DiagnosticsPage", FIF.INFO),
}
SETTINGS_GROUPS = (
    ("助手设置", ("models", "capabilities", "appearance", "qq")),
    ("资源管理", ("workspaces", "packs", "memory", "plugins")),
    ("系统", ("data", "diagnostics")),
)


class SettingsCenter(QWidget):
    """Same-window navigation; cached pages keep unsaved form edits."""

    vision_settings_changed = Signal()
    active_changed = Signal()
    appearance_changed = Signal(str, str)
    tts_preview_requested = Signal(str, str, object)
    tts_preview_cancel_requested = Signal(str)
    workspace_requested = Signal(str)
    closed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsWorkspace")
        self.setWindowTitle("PersonAI · 设置")
        self.resize(1180, 760)
        self._pages: dict[str, QWidget] = {}
        self._hosts: dict[str, QWidget] = {}
        self._nav_buttons: dict[str, QPushButton] = {}
        self._icon_buttons = []
        self._current_key = ""
        self._theme_key = None
        self._build_ui()
        self.apply_theme()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("settingsSidebar")
        self.sidebar.setFixedWidth(204)
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(12, 20, 12, 12)
        side.setSpacing(10)
        brand = QLabel("PersonAI")
        brand.setObjectName("settingsBrand")
        side.addWidget(brand)
        caption = QLabel("设置中心")
        caption.setObjectName("settingsBrandCaption")
        side.addWidget(caption)
        self.back_button = None
        if self.parent() is not None:
            self.back_button = self._nav_button("返回桌宠空间", FIF.RETURN)
            self.back_button.setObjectName("settingsBackButton")
            self.back_button.clicked.connect(lambda _checked=False: self.workspace_requested.emit(""))
            side.addWidget(self.back_button)
        nav_scroll = QScrollArea()
        nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav = QWidget()
        links = QVBoxLayout(nav)
        links.setContentsMargins(0, 12, 0, 0)
        links.setSpacing(3)
        for title, keys in SETTINGS_GROUPS:
            self._group_label(links, title)
            for key in keys:
                label, _, _, _, icon = SETTINGS_PAGES[key]
                button = self._nav_button(label, icon)
                button.setCheckable(True)
                button.clicked.connect(lambda _checked=False, target=key: self.open_page(target))
                self._nav_buttons[key] = button
                links.addWidget(button)
        links.addStretch(1)
        nav_scroll.setWidget(nav)
        side.addWidget(nav_scroll, 1)
        footer = QLabel("设置中心 · 本地配置")
        footer.setObjectName("settingsFooter")
        side.addWidget(footer)
        root.addWidget(self.sidebar)

        content = QWidget()
        content.setObjectName("settingsContent")
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        top = QFrame()
        top.setObjectName("settingsTopbar")
        head = QVBoxLayout(top)
        head.setContentsMargins(24, 18, 24, 18)
        head.setSpacing(5)
        self.breadcrumb = QLabel("助手设置")
        self.breadcrumb.setObjectName("settingsBreadcrumb")
        self.title = QLabel("设置")
        self.title.setObjectName("settingsTitle")
        self.description = QLabel("")
        self.description.setObjectName("settingsDescription")
        self.description.setWordWrap(True)
        head.addWidget(self.breadcrumb)
        head.addWidget(self.title)
        head.addWidget(self.description)
        body.addWidget(top)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        root.addWidget(content, 1)

    def _group_label(self, layout, text: str) -> None:
        label = QLabel(text)
        label.setObjectName("settingsNavGroup")
        layout.addWidget(label)

    def _nav_button(self, label: str, icon) -> QPushButton:
        button = QPushButton(icon.icon(), "  " + label)
        button.setProperty("settingsNav", True)
        button.setMinimumHeight(36)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._icon_buttons.append((button, icon))
        return button

    def open_page(self, key: str = "models") -> None:
        if key not in SETTINGS_PAGES:
            raise ValueError("Unknown settings page")
        self.apply_theme()
        label, description, module, class_name, _icon = SETTINGS_PAGES[key]
        if key not in self._pages:
            page = getattr(import_module(f".{module}", __package__), class_name)(self)
            self._pages[key] = page
            if key == "models":
                page.vision_settings_changed.connect(self.vision_settings_changed.emit)
                page.tts_preview_requested.connect(self.tts_preview_requested.emit)
                page.tts_preview_cancel_requested.connect(self.tts_preview_cancel_requested.emit)
                host = page
            else:
                host = QScrollArea()
                host.setWidgetResizable(True)
                host.setFrameShape(QFrame.Shape.NoFrame)
                host.setWidget(page)
                if key == "workspaces":
                    page.active_changed.connect(self.active_changed.emit)
                elif key == "appearance":
                    page.changed.connect(self._appearance_changed)
            self._hosts[key] = host
            self.stack.addWidget(host)
        self._current_key = key
        self.title.setText(label)
        self.description.setText(description)
        self.breadcrumb.setText("设置 / " + next(title for title, keys in SETTINGS_GROUPS if key in keys))
        for name, button in self._nav_buttons.items():
            button.setChecked(name == key)
        self.stack.setCurrentWidget(self._hosts[key])

    def apply_theme(self) -> None:
        theme = theme_presets.load_ui_theme()
        dark = theme_presets.resolve_dark_mode(theme["mode"])
        key = (theme["presetId"], theme["mode"], dark)
        if key == self._theme_key:
            return
        self._theme_key = key
        setTheme({"Light": Theme.LIGHT, "Dark": Theme.DARK}.get(theme["mode"], Theme.AUTO))
        palette = theme_presets.resolve_colors(theme["presetId"], dark)
        setThemeColor(palette["brand"])
        for button, icon in self._icon_buttons:
            button.setIcon(icon.icon())
        c = sui.colors()
        bg, panel = ("#171a21", "#20242e") if dark else ("#f6f5f2", "#ffffff")
        self.setStyleSheet(f"""
            QWidget#settingsWorkspace, QWidget#settingsContent {{ background:{bg}; }}
            QFrame#settingsSidebar, QFrame#settingsTopbar {{ background:{panel}; border:0; }}
            QFrame#settingsSidebar {{ border-right:1px solid {c['border']}; }}
            QFrame#settingsTopbar {{ border-bottom:1px solid {c['border']}; }}
            QLabel {{ color:{c['text']}; background:transparent; }}
            QLabel#settingsBrand {{ font-size:20px; font-weight:700; padding-left:10px; }}
            QLabel#settingsBrandCaption {{ color:{c['text_secondary']}; padding-left:10px; }}
            QLabel#settingsNavGroup {{ color:{c['text_muted']}; font-size:11px; padding:14px 10px 5px; }}
            QLabel#settingsFooter {{ color:{c['text_secondary']}; padding:10px; border-top:1px solid {c['border']}; }}
            QLabel#settingsTitle {{ font-size:23px; font-weight:600; }}
            QLabel#settingsBreadcrumb, QLabel#settingsDescription {{ color:{c['text_secondary']}; }}
            QPushButton[settingsNav="true"] {{ text-align:left; border:1px solid transparent;
                border-radius:8px; padding:5px 10px; background:transparent; color:{c['text']}; }}
            QPushButton[settingsNav="true"]:hover {{ background:{c['hover']}; }}
            QPushButton[settingsNav="true"]:checked {{ background:{c['accent_fill']};
                color:{c['accent_ink']}; border-color:{c['accent_line']}; font-weight:600; }}
            QPushButton[settingsNav="true"]:focus {{ border-color:{c['brand']}; }}
            QScrollArea, QScrollArea > QWidget > QWidget {{ background:transparent; border:0; }}
            QScrollBar:vertical {{ background:transparent; width:8px; margin:0; }}
            QScrollBar::handle:vertical {{ background:{c['border_strong']}; border-radius:4px; min-height:28px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
        """)
        appearance = self._pages.get("appearance")
        if appearance is not None:
            appearance.refresh()

    def _appearance_changed(self, preset_id: str, mode: str) -> None:
        self.apply_theme()
        self.appearance_changed.emit(preset_id, mode)

    def set_tts_preview_state(self, request_id: str, state: str, message: str) -> None:
        page = self._pages.get("models")
        if page is not None:
            page.handle_tts_preview_state(request_id, state, message)

    def resizeEvent(self, event) -> None:
        self.sidebar.setFixedWidth(172 if self.width() < 1100 else 204)
        super().resizeEvent(event)

    def showEvent(self, event) -> None:
        self.apply_theme()
        if not self._current_key:
            self.open_page()
        super().showEvent(event)

    def closeEvent(self, event) -> None:
        self.closed.emit()
        super().closeEvent(event)

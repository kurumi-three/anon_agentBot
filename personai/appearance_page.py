"""设置中心 · 外观页。

选颜色预设与明暗模式。两者都存在 app-config.json 的单个 uiTheme 键里
（见 theme_presets），改动即时保存——照 capabilities_page 的「改动即存」模式。

预设的取色是唯一事实源之一：React 桌宠空间从快照读同一份，
所以这里换预设后，桌宠空间顶栏的显示也会跟上（下次推快照时生效）。
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QGridLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    InfoBar,
    InfoBarPosition,
    SubtitleLabel,
)

from . import settings_ui as sui
from . import theme_presets
from .log import get_logger

_log = get_logger("appearance_page")

_MODE_LABELS = (
    ("Light", "浅色", "始终使用浅色配色。"),
    ("Dark", "深色", "始终使用深色配色。"),
    ("Auto", "跟随系统", "根据系统的应用主题自动切换。"),
)


def _swatch(color: str, size: int = 18) -> QPixmap:
    """圆形色块，用于预设预览与选中标记。"""
    pm = QPixmap(size, size)
    pm.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(0, 0, size, size)
    painter.end()
    return pm


class _PresetRow(QWidget):
    """一行预设：色块 + 名称 + 选中态描边。整行可点。

    刻意不改自身几何（只有颜色变化），避免在分层窗口下触发
    Live2D 表面陈旧的问题。
    """

    def __init__(self, preset: dict, on_pick, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._preset_id = str(preset["id"])
        self._on_pick = on_pick
        self._active = False
        self.setObjectName("appearanceChoice")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)

        brand = QLabel()
        brand.setPixmap(_swatch(str(preset.get("brand") or sui.colors()["brand"])))
        layout.addWidget(brand)

        accent = QLabel()
        accent.setPixmap(_swatch(str(preset.get("accent") or sui.colors()["accent"])))
        layout.addWidget(accent)

        name = BodyLabel(str(preset.get("label") or self._preset_id))
        layout.addWidget(name)
        layout.addStretch(1)

        self._check = CaptionLabel("")
        layout.addWidget(self._check)

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._apply_style()

    def _apply_style(self) -> None:
        c = sui.colors()
        if self._active:
            self.setStyleSheet(
                f"QWidget#appearanceChoice{{background:{c['accent_fill']};"
                f"border:1px solid {c['accent_line']};border-radius:10px;}}"
            )
            self._check.setText("✓")
            self._check.setStyleSheet(f"color:{c['accent_ink']};font-weight:600;")
        else:
            self.setStyleSheet(
                f"QWidget#appearanceChoice{{background:transparent;"
                f"border:1px solid {c['border']};border-radius:10px;}}"
            )
            self._check.setText("")

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self._apply_style()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_pick(self._preset_id)
        super().mouseReleaseEvent(event)


class _ModeRow(QWidget):
    """一行明暗模式。同样整行可点、只改色不改几何。"""

    def __init__(self, mode: str, title: str, caption: str, on_pick, parent=None) -> None:
        super().__init__(parent)
        self._mode = mode
        self._on_pick = on_pick
        self._active = False
        self.setObjectName("appearanceChoice")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)

        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(BodyLabel(title))
        hint = CaptionLabel(caption)
        hint.setWordWrap(True)
        text.addWidget(hint)
        layout.addLayout(text)
        layout.addStretch(1)

        self._check = CaptionLabel("")
        layout.addWidget(self._check)

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._apply_style()

    def _apply_style(self) -> None:
        c = sui.colors()
        if self._active:
            self.setStyleSheet(
                f"QWidget#appearanceChoice{{background:{c['accent_fill']};"
                f"border:1px solid {c['accent_line']};border-radius:10px;}}"
            )
            self._check.setText("✓")
            self._check.setStyleSheet(f"color:{c['accent_ink']};font-weight:600;")
        else:
            self.setStyleSheet(
                f"QWidget#appearanceChoice{{background:transparent;"
                f"border:1px solid {c['border']};border-radius:10px;}}"
            )
            self._check.setText("")

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self._apply_style()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_pick(self._mode)
        super().mouseReleaseEvent(event)


class AppearancePage(QWidget):
    """外观：颜色预设 + 明暗模式。"""

    # 预设/明暗变更后发出，携带 presetId 与 mode。
    # 主窗口据此让桌宠空间重推快照，两边不用互相读盘。
    changed = Signal(str, str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("appearancePage")
        self._preset_rows: dict[str, _PresetRow] = {}
        self._mode_rows: dict[str, _ModeRow] = {}
        self._build_ui()
        self.refresh()

    # ── UI ──

    def _panel(self, name: str, title: str, caption: str = "") -> tuple[QWidget, QVBoxLayout]:
        panel = QWidget()
        panel.setObjectName(name)
        panel.setStyleSheet(sui.panel_qss(name))
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)
        layout.addWidget(BodyLabel(title))
        if caption:
            hint = CaptionLabel(caption)
            hint.setWordWrap(True)
            layout.addWidget(hint)
        return panel, layout

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*sui.page_margins())
        root.setSpacing(sui.page_spacing())

        root.addWidget(SubtitleLabel("外观"))
        hint = CaptionLabel(
            "选择配色预设与明暗模式，改动即时保存。"
            "工作页面与设置中心共用配色和明暗，无需重新打开窗口。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        # 配色预设
        preset_panel, preset_layout = self._panel(
            "appearancePresetPanel",
            "配色预设",
            "主色决定导航栏、主按钮与选中态；强调色用于次要高亮。",
        )
        preset_grid = QGridLayout()
        preset_grid.setSpacing(10)
        for index, preset in enumerate(theme_presets.preset_options()):
            row = _PresetRow(preset, self._on_pick_preset)
            row.setMinimumHeight(60)
            self._preset_rows[str(preset["id"])] = row
            preset_grid.addWidget(row, index // 2, index % 2)
        preset_layout.addLayout(preset_grid)
        root.addWidget(preset_panel)

        # 明暗模式
        mode_panel, mode_layout = self._panel(
            "appearanceModePanel",
            "明暗模式",
            "应用于工作页面和设置中心。",
        )
        for mode, title, caption in _MODE_LABELS:
            row = _ModeRow(mode, title, caption, self._on_pick_mode)
            self._mode_rows[mode] = row
            mode_layout.addWidget(row)
        root.addWidget(mode_panel)

        root.addStretch(1)

    # ── 状态 ──

    def refresh(self) -> None:
        """按已存的 uiTheme 刷新选中态。"""
        theme = theme_presets.load_ui_theme()
        for preset_id, row in self._preset_rows.items():
            row.set_active(preset_id == theme["presetId"])
        for mode, row in self._mode_rows.items():
            row.set_active(mode == theme["mode"])

    def _persist(self, preset_id: str, mode: str, message: str) -> None:
        try:
            theme_presets.save_ui_theme(preset_id, mode)
        except Exception:  # noqa: BLE001
            _log.warning("保存外观设置失败", exc_info=True)
            InfoBar.error(
                "保存失败",
                "无法写入 app-config.json，请检查数据目录权限。",
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4000,
            )
            return
        self.refresh()
        self.changed.emit(preset_id, mode)
        InfoBar.success(
            "已保存",
            message,
            parent=self,
            position=InfoBarPosition.TOP,
            duration=2500,
        )

    def _on_pick_preset(self, preset_id: str) -> None:
        current = theme_presets.load_ui_theme()
        label = theme_presets.THEME_PRESETS.get(preset_id, {}).get("label", preset_id)
        self._persist(
            preset_id,
            current["mode"],
            f"已切换到「{label}」。",
        )

    def _on_pick_mode(self, mode: str) -> None:
        current = theme_presets.load_ui_theme()
        self._persist(
            current["presetId"],
            mode,
            "明暗模式已更新。",
        )
